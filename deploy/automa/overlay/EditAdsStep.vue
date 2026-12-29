<template>
  <div class="space-y-4">
    <template v-if="blockType === 'ads-review'">
      <label class="block">
        <span class="font-medium">审核查询间隔（秒）</span>
        <input
          :value="data.intervalSeconds ?? 15"
          class="am-ads-input"
          type="number"
          min="10"
          max="60"
          step="1"
          @input="updateData({ intervalSeconds: $event.target.value === '' ? '' : $event.target.valueAsNumber })"
        />
      </label>
    </template>
    <template v-else>
      <label v-if="standalone" class="block">
        <span class="font-medium">页面动作</span>
        <select
          :value="data.control || ''"
          aria-label="页面动作"
          class="am-ads-input"
          @change="changeControl($event.target.value)"
        >
          <option value="" disabled>选择要执行的动作</option>
          <option v-for="entry in standaloneControls" :key="entry.id" :value="entry.id">
            {{ kinds[entry.kind] }} · {{ entry.title }}
          </option>
        </select>
      </label>

      <div v-for="entry in activeControls" :key="entry.id" class="am-ads-action">
        <p class="font-medium">{{ kinds[entry.kind] }} · {{ entry.title }}</p>
        <p v-if="entry.id === 'business.website'" class="text-sm text-gray-600 dark:text-gray-200">
          填写值来自任务参数「网站地址」
        </p>
        <p v-if="!entry.standalone" class="text-sm text-gray-600 dark:text-gray-200">
          {{ entry.kind === 'fill' ? '填写值来自本次任务资料' : '执行前按本次任务预授权核对' }}
        </p>
        <label class="mt-2 block text-sm">
          <span>{{ entry.title }}的网页名称</span>
          <input
            :value="standalone ? data.label : data.actions?.[entry.id] || ''"
            type="text"
            class="am-ads-input"
            maxlength="100"
            autocomplete="off"
            placeholder="留空使用默认名称"
            @input="changeLabel(entry.id, $event.target.value)"
          />
        </label>
      </div>
    </template>
  </div>
</template>

<script setup>
import ADS_CONTROLS from '@/utils/ads-actions.json';
import { computed } from 'vue';

const props = defineProps({
  data: { type: Object, default: () => ({}) },
  blockType: { type: String, required: true },
  blockId: { type: String, default: '' },
});
const emit = defineEmits(['update:data']);

const titles = {
  'intro.start': '开始开户按钮',
  'business.website': '网站地址输入框',
  'business.next': '网站页下一步按钮',
  'review.description': '业务描述输入框',
  'review.product': '产品或服务输入框',
  'review.next': '业务资料页下一步按钮',
  'link.skip': '关联账号页跳过按钮',
  'goal.account': '仅设置账号选项',
  'leave.confirm': '离开广告系列确认按钮',
  'settings.continue': '账号设置确认按钮',
  'billing.submit': '账单提交按钮',
  'billing.name': '账单姓名输入框',
  'billing.street': '账单街道地址输入框',
  'billing.city': '账单城市输入框',
  'billing.state': '账单州或省控件',
  'billing.zip': '账单邮编输入框',
  'payment.save': '付款方式保存按钮',
  'payment.card_number': '卡号输入框',
  'payment.expiry': '银行卡有效期输入框',
  'payment.cvv': '银行卡安全码输入框',
  'payment.name': '持卡人姓名输入框',
  'tag.later': '稍后设置标签按钮',
  'receipt.dismiss': '确认回执关闭按钮',
  'identity.full_name': '验证姓名输入框',
  'identity.street': '验证街道地址输入框',
  'identity.city': '验证城市输入框',
  'identity.state': '验证州或省控件',
  'identity.zip': '验证邮编输入框',
  'identity.dob': '出生日期输入框',
  'identity.ssn': '社会保障号码输入框',
};
const kinds = { click: '点击', fill: '填写', clear: '清空' };
const controls = Object.entries(titles).map(([id, title]) => ({ id, title, ...ADS_CONTROLS[id] }));
const standaloneControls = controls.filter(entry => entry.standalone);
const standalone = computed(() => props.blockType === 'ads-action');
const activeControls = computed(() => standalone.value
  ? standaloneControls.filter(entry => entry.id === props.data.control)
  : controls.filter(entry => entry.node === props.blockType));

function updateData(changes) {
  emit('update:data', { ...props.data, ...changes });
}

function changeControl(control) {
  updateData({ control, label: '', description: titles[control] });
}

function changeLabel(control, label) {
  if (standalone.value) updateData({ label });
  else updateData({ actions: { ...props.data.actions, [control]: label } });
}
</script>

<style scoped>
.am-ads-input {
  @apply mt-1 w-full rounded-lg border border-gray-200 bg-white p-2 text-gray-800;
  @apply dark:border-gray-600 dark:bg-gray-800 dark:text-gray-100;
}
.am-ads-action {
  @apply rounded-lg border border-gray-200 p-3 dark:border-gray-600;
}
</style>
