<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button
          v-if="isAccidentModule"
          class="btn primary"
          data-testid="batch-dispatch"
          type="button"
          :disabled="!selectedIds.length"
          @click="openDispatch"
        >
          批量下达排查{{ selectedIds.length ? `（${selectedIds.length}）` : '' }}
        </button>
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-if="isAccidentModule" class="select-col">
            <input
              type="checkbox"
              data-testid="select-all-accidents"
              :checked="allConfirmedSelected"
              @change="toggleAllConfirmed"
            />
          </th>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th v-if="isAccidentModule">排查状态</th>
          <th v-if="isAccidentModule">当前待查项</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="row in rows"
          :key="String(row.id)"
          :data-testid="`row-${row.id}`"
          :data-status="String(row.status)"
          :class="{ selected: selectedIds.includes(Number(row.id)) }"
        >
          <td v-if="isAccidentModule" class="select-col">
            <input
              v-if="row.status === '已确认'"
              type="checkbox"
              :data-testid="`select-${row.id}`"
              :checked="selectedIds.includes(Number(row.id))"
              @change="toggleSelected(Number(row.id))"
            />
            <span v-else class="muted">—</span>
          </td>
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td v-if="isAccidentModule">
            <span class="badge" :data-testid="`investigate-status-${row.id}`">
              {{ row['排查状态'] || '未分派' }}
            </span>
          </td>
          <td v-if="isAccidentModule">{{ row['当前待查项'] || '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + (isAccidentModule ? 5 : 2)" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="showDispatch" class="modal-backdrop" data-testid="dispatch-modal">
      <div class="modal wide">
        <h3>批量下达事故排查</h3>
        <p class="page-desc">
          已选 {{ selectedIds.length }} 起已确认事故。同一整改班组、同一排查原因会合并为一张排查事项；
          初步原因仍需核对的记录会留在分派单内但暂不下发。
        </p>
        <form class="dispatch-form" @submit.prevent="submitDispatch">
          <label class="create-field">
            <span>整改班组</span>
            <input v-model="dispatchValues.team" data-testid="dispatch-team" required />
          </label>
          <label class="create-field">
            <span>批次键（同一批重试只补办未下发原因）</span>
            <input v-model="dispatchValues.batchKey" data-testid="dispatch-batch-key" />
          </label>

          <table class="data-table compact">
            <thead>
              <tr>
                <th>事故</th>
                <th>上报原因</th>
                <th>排查原因</th>
                <th>初步原因待核对</th>
                <th>整改责任人</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in selectedRows" :key="String(row.id)" :data-testid="`dispatch-row-${row.id}`">
                <td>{{ row['事故类型'] }}（{{ row['登记编号'] }}）</td>
                <td>{{ row['初步原因'] || '—' }}</td>
                <td>
                  <input
                    v-model="dispatchValues.causes[Number(row.id)]"
                    :data-testid="`dispatch-cause-${row.id}`"
                    placeholder="按实际排查原因办单"
                  />
                </td>
                <td>
                  <input
                    type="checkbox"
                    :data-testid="`dispatch-pending-${row.id}`"
                    :checked="dispatchValues.pending.includes(Number(row.id))"
                    @change="togglePending(Number(row.id))"
                  />
                </td>
                <td>
                  <input
                    v-model="dispatchValues.responsibles[Number(row.id)]"
                    :data-testid="`dispatch-responsible-${row.id}`"
                  />
                </td>
              </tr>
            </tbody>
          </table>

          <div class="page-actions">
            <button class="btn" type="button" @click="showDispatch = false">取消</button>
            <button class="btn primary" type="submit" data-testid="submit-dispatch" :disabled="dispatching">
              {{ dispatching ? '下达中…' : '确认下达排查' }}
            </button>
          </div>
        </form>

        <div v-if="dispatchResponse" class="dispatch-result" data-testid="dispatch-result">
          <p class="dispatch-result-message">{{ dispatchResponse.message }}</p>
          <table class="data-table compact">
            <thead>
              <tr>
                <th>事故</th>
                <th>受理结果</th>
                <th>状态</th>
                <th>排查原因</th>
                <th>整改责任人</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="result in dispatchResponse.results"
                :key="result.accident_id"
                :data-testid="`dispatch-result-${result.accident_id}`"
              >
                <td>{{ result.accident_id }}</td>
                <td>
                  <span class="badge" :class="result.dispatched ? 'ok' : 'warn'">
                    {{ result.dispatched ? '已下达' : result.duplicate ? '已存在' : '未下发' }}
                  </span>
                </td>
                <td>{{ result.status }}</td>
                <td>{{ result.cause }}</td>
                <td>{{ result['整改责任人'] }}</td>
                <td>{{ result.message }}</td>
              </tr>
            </tbody>
          </table>
          <div class="page-actions">
            <RouterLink
              v-if="dispatchResponse.batch"
              class="btn primary"
              data-testid="open-dispatch-batches"
              :to="`/accident_dispatch?batch=${dispatchResponse.batch.id}`"
            >
              查看分派单并逐起办理
            </RouterLink>
            <button class="btn" type="button" @click="showDispatch = false">关闭</button>
          </div>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { dispatchBatch } from '@/api/dispatch-service'
import type { BatchCreateResponse } from '@/api/dispatch-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const isAccidentModule = meta.key === 'accident_log'
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const selectedIds = ref<number[]>([])
const showDispatch = ref(false)
const dispatching = ref(false)
const dispatchResponse = ref<BatchCreateResponse | null>(null)
const dispatchValues = ref<{
  team: string
  batchKey: string
  causes: Record<number, string>
  responsibles: Record<number, string>
  pending: number[]
}>({ team: '', batchKey: '', causes: {}, responsibles: {}, pending: [] })

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)
const confirmedRows = computed(() => rows.value.filter((row) => row.status === '已确认'))
const selectedRows = computed(() =>
  confirmedRows.value.filter((row) => selectedIds.value.includes(Number(row.id))),
)
const allConfirmedSelected = computed(
  () => confirmedRows.value.length > 0 && selectedIds.value.length === confirmedRows.value.length,
)

function toggleSelected(id: number) {
  selectedIds.value = selectedIds.value.includes(id)
    ? selectedIds.value.filter((item) => item !== id)
    : [...selectedIds.value, id]
}

function toggleAllConfirmed() {
  selectedIds.value = allConfirmedSelected.value
    ? []
    : confirmedRows.value.map((row) => Number(row.id))
}

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

function openDispatch() {
  errorMessage.value = ''
  dispatchResponse.value = null
  dispatchValues.value = {
    team: '整改班组',
    batchKey: `ACC-${Date.now()}`,
    causes: Object.fromEntries(
      selectedRows.value.map((row) => [Number(row.id), String(row['初步原因'] || '')]),
    ),
    responsibles: Object.fromEntries(
      selectedRows.value.map((row) => [
        Number(row.id),
        String(row['整改责任人'] || row['负责人'] || ''),
      ]),
    ),
    pending: [],
  }
  showDispatch.value = true
}

function togglePending(id: number) {
  dispatchValues.value.pending = dispatchValues.value.pending.includes(id)
    ? dispatchValues.value.pending.filter((item) => item !== id)
    : [...dispatchValues.value.pending, id]
}

async function submitDispatch() {
  dispatching.value = true
  errorMessage.value = ''
  try {
    const payload = {
      accident_ids: selectedIds.value,
      整改班组: dispatchValues.value.team,
      原因明细: Object.fromEntries(
        Object.entries(dispatchValues.value.causes).filter(([, value]) => String(value).trim()),
      ),
      待核对事故: dispatchValues.value.pending,
      批次键: dispatchValues.value.batchKey,
    }
    const result = await dispatchBatch(payload)
    dispatchResponse.value = result
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '批量下达失败'
  } finally {
    dispatching.value = false
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
    selectedIds.value = selectedIds.value.filter((id) =>
      payload.items.some((row) => Number(row.id) === id && row.status === '已确认'),
    )
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
