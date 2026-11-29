<template>
  <section class="page" data-module="accident_dispatch">
    <header class="page-head">
      <div>
        <h2>事故成因分派单</h2>
        <p class="page-desc">
          隐患整改落实事故成因分派单：整改班组按实际排查原因接单办单，接单结果回写事故排查清单，
          办完按真实下达范围提请验收。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="refresh-dispatch" @click="reload">刷新</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">分派批次</span>
        <strong class="stat-value">{{ batches.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">未接到排查</span>
        <strong class="stat-value">{{ totalNotAccepted }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">可提请验收</span>
        <strong class="stat-value">{{ totalEligible }}</strong>
      </article>
    </div>

    <p v-if="errorMessage" class="error-text" data-testid="dispatch-error">{{ errorMessage }}</p>

    <div class="dispatch-layout">
      <aside class="batch-list">
        <button
          v-for="batch in batches"
          :key="batch.id"
          class="batch-card"
          type="button"
          :class="{ active: batch.id === activeBatchId }"
          :data-testid="`batch-${batch.id}`"
          @click="selectBatch(batch.id)"
        >
          <strong>{{ batch.分派单号 }}</strong>
          <span class="badge">{{ batch.status }}</span>
          <span class="batch-meta">
            {{ batch.item_count }} 项 / {{ batch.事故数 }} 起 · {{ batch.整改班组 }}
          </span>
          <span v-if="batch.待核对原因数" class="entity-warn">{{ batch.待核对原因数 }} 起原因待核对</span>
        </button>
        <p v-if="!batches.length" class="empty-state">暂无分派单，请先在事故上报中多选已确认事故批量下达排查。</p>
      </aside>

      <div v-if="detail" class="batch-detail" data-testid="batch-detail">
        <div class="detail-head">
          <div>
            <h3>{{ detail.分派单号 }} · {{ detail.status }}</h3>
            <p class="page-desc">
              整改班组：{{ detail.整改班组 }} ｜ 隐患单：{{ detail['隐患单号'] || '—' }} ｜
              下达 {{ detail.事故数 }} 起，未接到 {{ detail.待受理事故数 }} 起
            </p>
          </div>
          <div class="page-actions">
            <button class="btn" type="button" data-testid="retry-batch" @click="retry">
              重试补办未下发原因
            </button>
            <button
              class="btn primary"
              type="button"
              data-testid="request-verification"
              @click="requestVerify"
            >
              按真实下达范围提请验收
            </button>
          </div>
        </div>

        <p v-if="actionMessage" class="notice-text" data-testid="action-message">{{ actionMessage }}</p>

        <h4>排查事项</h4>
        <table class="data-table">
          <thead>
            <tr>
              <th>分派单号</th>
              <th>排查原因</th>
              <th>整改班组</th>
              <th>关联事故</th>
              <th>状态</th>
              <th>逐起办理</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in detail.items" :key="item.id" :data-testid="`item-${item.id}`">
              <td>{{ item.分派单号 }}</td>
              <td>{{ item.排查原因 }}</td>
              <td>{{ item.整改班组 }}</td>
              <td>{{ item.accident_ids.join('、') }}</td>
              <td><span class="badge">{{ item.status }}</span></td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`item-accept-${item.id}`" @click="runItem(item.id, 'accept')">
                  接单
                </button>
                <button class="link" type="button" :data-testid="`item-handover-${item.id}`" @click="runItem(item.id, 'handover')">
                  当班交接
                </button>
                <button class="link" type="button" :data-testid="`item-execute-${item.id}`" @click="runItem(item.id, 'execute')">
                  执行排查
                </button>
              </td>
            </tr>
            <tr v-if="!detail.items.length">
              <td colspan="6" class="empty-state">暂无已下达事项，所有原因可能仍在核对中。</td>
            </tr>
          </tbody>
        </table>

        <h4>事故受理结果（逐条查看）</h4>
        <table class="data-table">
          <thead>
            <tr>
              <th>事故</th>
              <th>原因</th>
              <th>整改责任人</th>
              <th>受理状态</th>
              <th>验收资格</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in acceptance"
              :key="row.accident_id"
              :data-testid="`accept-row-${row.accident_id}`"
            >
              <td>
                {{ row.accident_id }} · {{ row.事故类型 }}
                <span v-if="row.未接到" class="entity-warn">未接到</span>
              </td>
              <td>{{ row.原因 }}</td>
              <td>{{ row.整改责任人 }}</td>
              <td>
                <span
                  class="badge"
                  :class="{ ok: row.已执行, warn: row.未接到, done: row.已提请验收 }"
                  :data-testid="`accept-status-${row.accident_id}`"
                >
                  {{ row.status }}
                </span>
                <small class="muted">{{ row.message }}</small>
              </td>
              <td>{{ row.验收资格 ? '可提请验收' : row.已提请验收 ? '已提请' : '未满足' }}</td>
              <td class="row-actions">
                <button
                  v-if="row.item_id"
                  class="link"
                  type="button"
                  :data-testid="`accept-accident-${row.accident_id}`"
                  @click="actAccident(row.item_id, row.accident_id, 'accept')"
                >
                  接单
                </button>
                <button
                  v-if="row.item_id"
                  class="link"
                  type="button"
                  :data-testid="`handover-accident-${row.accident_id}`"
                  @click="actAccident(row.item_id, row.accident_id, 'handover')"
                >
                  当班交接
                </button>
                <button
                  v-if="row.item_id"
                  class="link"
                  type="button"
                  :data-testid="`execute-accident-${row.accident_id}`"
                  @click="actAccident(row.item_id, row.accident_id, 'execute')"
                >
                  执行排查
                </button>
                <button
                  class="link"
                  type="button"
                  :data-testid="`correct-accident-${row.accident_id}`"
                  @click="startCorrect(row.accident_id)"
                >
                  更正原因
                </button>
                <button
                  class="link"
                  type="button"
                  :data-testid="`scope-accident-${row.accident_id}`"
                  @click="showScope(row.accident_id)"
                >
                  负责范围
                </button>
              </td>
            </tr>
            <tr v-if="!acceptance.length">
              <td colspan="6" class="empty-state">暂无事故受理记录。</td>
            </tr>
          </tbody>
        </table>

        <div v-if="correcting" class="inline-form" data-testid="correct-form">
          <h4>更正事故 {{ correcting }} 原因</h4>
          <p class="page-desc">
            已受理/交接/执行的原因更正会保留前后责任，并把新原因作为当前待查项重新下发；
            未受理的原因直接在原事项内更新。
          </p>
          <label class="create-field">
            <span>更正原因</span>
            <input v-model="correctValues.cause" data-testid="correct-cause" />
          </label>
          <label class="create-field">
            <span>整改责任人</span>
            <input v-model="correctValues.responsible" data-testid="correct-responsible" />
          </label>
          <label class="create-field">
            <span>核对人</span>
            <input v-model="correctValues.checker" data-testid="correct-checker" />
          </label>
          <div class="page-actions">
            <button class="btn" type="button" @click="correcting = 0">取消</button>
            <button class="btn primary" type="button" data-testid="submit-correct" @click="submitCorrect">
              提交更正
            </button>
          </div>
        </div>

        <div v-if="scope" class="scope-panel" data-testid="scope-panel">
          <h4>事故 {{ scope.accident_id }} 负责范围</h4>
          <p class="page-desc">
            当前原因：{{ scope.当前原因 }} ｜ 当前整改责任人：{{ scope.当前整改责任人 }} ｜
            状态：{{ scope.当前状态 }} ｜ 原上报人：{{ scope.原上报人 }}
          </p>
          <table class="data-table compact">
            <thead>
              <tr>
                <th>分派单号</th>
                <th>排查原因</th>
                <th>整改责任人</th>
                <th>状态</th>
                <th>当前/留档</th>
                <th>排查结果</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="entry in scope.负责范围" :key="`${entry.item_id}-${entry.排查原因}`">
                <td>{{ entry.分派单号 }}</td>
                <td>{{ entry.排查原因 }}</td>
                <td>{{ entry.整改责任人 }}</td>
                <td>{{ entry.status }}</td>
                <td>{{ entry.当前 ? '当前' : entry.已留档 ? '已留档' : '—' }}</td>
                <td>{{ entry.排查结果 || '—' }}</td>
              </tr>
            </tbody>
          </table>
          <div v-if="scope.原因历史.length" class="history-list">
            <h4>原因更正前后责任</h4>
            <p v-for="(entry, index) in scope.原因历史" :key="index" class="history-row">
              {{ entry.更正时间 }} · {{ entry.阶段 }}：{{ entry.更正前原因 }}（{{ entry.原责任人 }}）
              → {{ entry.更正后原因 }}（{{ entry.新责任人 }}）
              <span class="entity-warn" v-if="entry.保留前后责任">保留前后责任</span>
            </p>
          </div>
        </div>

        <div v-if="verificationMessage" class="notice-text" data-testid="verification-message">
          {{ verificationMessage }}
        </div>
      </div>

      <div v-else class="batch-detail empty-state">请选择左侧分派单查看受理结果与验收资格。</div>
    </div>

    <h3>事故排查清单</h3>
    <table class="data-table">
      <thead>
        <tr>
          <th>事故</th>
          <th>当前原因</th>
          <th>整改责任人</th>
          <th>原上报人</th>
          <th>状态</th>
          <th>当前待查项</th>
          <th>已执行排查</th>
          <th>验收资格</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in investigations" :key="row.id" :data-testid="`investigation-${row.accident_id}`">
          <td>{{ row.accident_id }} · {{ row.事故类型 }}</td>
          <td>{{ row.当前原因 }}</td>
          <td>{{ row.整改责任人 }}</td>
          <td>{{ row.原上报人 }}</td>
          <td><span class="badge">{{ row.status }}</span></td>
          <td>{{ row.当前待查项 ? `${row.当前待查项.原因}（${row.当前待查项.status}）` : '—' }}</td>
          <td>{{ row.已执行排查.length }} 次</td>
          <td>{{ row.验收资格 ? '可提请验收' : '未满足' }}</td>
        </tr>
        <tr v-if="!investigations.length">
          <td colspan="8" class="empty-state">暂无事故排查记录。</td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import {
  accidentAction,
  accidentScope,
  batchEligibility,
  batchResults,
  correctCause,
  investigationList,
  itemAction,
  listBatches,
  requestVerification,
  retryBatch,
} from '@/api/dispatch-service'
import type {
  AcceptRow,
  DispatchBatch,
  InvestigationRow,
  ScopeResult,
} from '@/api/dispatch-service'

const route = useRoute()
const batches = ref<DispatchBatch[]>([])
const activeBatchId = ref(0)
const detail = ref<DispatchBatch | null>(null)
const acceptance = ref<AcceptRow[]>([])
const eligibility = ref<{ 验收资格: AcceptRow[]; 未接到: AcceptRow[] }>({ 验收资格: [], 未接到: [] })
const investigations = ref<InvestigationRow[]>([])
const errorMessage = ref('')
const actionMessage = ref('')
const verificationMessage = ref('')
const scope = ref<ScopeResult | null>(null)
const correcting = ref(0)
const correctValues = ref({ cause: '', responsible: '', checker: '' })

const totalNotAccepted = computed(() =>
  batches.value.reduce((sum, batch) => sum + (batch.待受理事故数 || 0), 0),
)
const totalEligible = computed(() => eligibility.value.验收资格.length)

async function reload() {
  errorMessage.value = ''
  try {
    const data = await listBatches()
    batches.value = data.items
    const requested = Number(route.query.batch || 0)
    if (!activeBatchId.value && batches.value.length) {
      activeBatchId.value = requested || batches.value[0].id
    }
    if (activeBatchId.value) await loadDetail(activeBatchId.value)
    await loadInvestigations()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '分派单读取失败'
  }
}

async function loadDetail(batchId: number) {
  const [resultData, eligibilityData] = await Promise.all([
    batchResults(batchId),
    batchEligibility(batchId),
  ])
  detail.value = resultData.batch
  acceptance.value = resultData.results
  eligibility.value = { 验收资格: eligibilityData.验收资格, 未接到: eligibilityData.未接到 }
}

async function loadInvestigations() {
  const data = await investigationList()
  investigations.value = data.items
}

async function selectBatch(batchId: number) {
  activeBatchId.value = batchId
  scope.value = null
  correcting.value = 0
  actionMessage.value = ''
  verificationMessage.value = ''
  try {
    await loadDetail(batchId)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '分派单读取失败'
  }
}

async function runItem(itemId: number, action: string) {
  actionMessage.value = ''
  try {
    const result = await itemAction(itemId, action)
    actionMessage.value = result.message
    await loadDetail(activeBatchId.value)
    await loadInvestigations()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '事项办理失败'
  }
}

async function actAccident(itemId: number, accidentId: number, action: string) {
  actionMessage.value = ''
  try {
    const result = await accidentAction(itemId, accidentId, action)
    actionMessage.value = `事故 ${accidentId}：${result.message}`
    await loadDetail(activeBatchId.value)
    await loadInvestigations()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '逐起办理失败'
  }
}

function startCorrect(accidentId: number) {
  const row = acceptance.value.find((item) => item.accident_id === accidentId)
  correcting.value = accidentId
  scope.value = null
  correctValues.value = {
    cause: row?.原因 || '',
    responsible: row?.整改责任人 || '',
    checker: '安监员',
  }
}

async function submitCorrect() {
  if (!correcting.value) return
  try {
    const result = await correctCause(correcting.value, {
      更正原因: correctValues.value.cause,
      整改责任人: correctValues.value.responsible,
      核对人: correctValues.value.checker,
    })
    actionMessage.value = result.message
    correcting.value = 0
    await loadDetail(activeBatchId.value)
    await loadInvestigations()
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '原因更正失败'
  }
}

async function showScope(accidentId: number) {
  try {
    scope.value = await accidentScope(accidentId)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '负责范围读取失败'
  }
}

async function retry() {
  actionMessage.value = ''
  try {
    const result = await retryBatch(activeBatchId.value)
    actionMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '重试失败'
  }
}

async function requestVerify() {
  verificationMessage.value = ''
  try {
    const result = await requestVerification(activeBatchId.value)
    const scopeText = result.verification.验收范围.join('、') || '无'
    const notReady = result.not_ready.map((row) => row.accident_id).join('、') || '无'
    verificationMessage.value =
      `${result.message}；验收范围：${scopeText}；未纳入：${notReady}` +
      (result.verification.scope_complete ? '；范围已完整' : '；仍有未办结排查')
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '提请验收失败'
  }
}

watch(
  () => route.query.batch,
  (value) => {
    if (value && Number(value) !== activeBatchId.value) void selectBatch(Number(value))
  },
)

onMounted(reload)
</script>

<style scoped>
.dispatch-layout { display: grid; grid-template-columns: 260px 1fr; gap: 14px; margin-bottom: 18px; }
.batch-list { display: flex; flex-direction: column; gap: 8px; }
.batch-card { text-align: left; border: 1px solid var(--border); background: #fff; border-radius: 8px; padding: 10px; cursor: pointer; display: grid; gap: 4px; }
.batch-card.active { border-color: var(--brand); box-shadow: 0 0 0 1px var(--brand) inset; }
.batch-meta { font-size: 12px; color: var(--muted); }
.batch-detail { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
.detail-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.badge { display: inline-block; border-radius: 999px; padding: 1px 8px; font-size: 12px; background: #eef2f7; color: #334155; }
.badge.ok { background: #dcfce7; color: #166534; }
.badge.warn { background: #fef3c7; color: #92400e; }
.badge.done { background: #dbeafe; color: #1d4ed8; }
.muted { color: var(--muted); font-size: 12px; }
select-col { width: 34px; }
tr.selected td { background: #eff6ff; }
.modal.wide { width: min(860px, 100%); }
.data-table.compact th, .data-table.compact td { padding: 6px 8px; }
.dispatch-form { display: grid; gap: 10px; }
.inline-form { border: 1px dashed var(--border); border-radius: 8px; padding: 12px; margin: 12px 0; }
.scope-panel { border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin: 12px 0; background: #fafbfc; }
.notice-text { background: #eff6ff; color: #1d4ed8; padding: 8px 10px; border-radius: 6px; font-size: 13px; }
.entity-warn { color: #92400e; font-size: 12px; }
.history-row { font-size: 12px; color: #334155; margin: 4px 0; }
.dispatch-result { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 10px; }
.dispatch-result-message { color: #1d4ed8; font-size: 13px; }
</style>
