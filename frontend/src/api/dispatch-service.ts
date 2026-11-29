/** 事故成因分派单接口封装：批量下达、重试、逐起办理、更正与验收。 */
import { request } from './client'

export type DispatchResult = {
  accident_id: number
  ok: boolean
  dispatched: boolean
  duplicate?: boolean
  merged?: boolean
  status: string
  item_id?: number | null
  batch_id?: number
  cause?: string
  整改责任人?: string
  message: string
  reason?: string
}

export type DispatchItem = {
  id: number
  batch_id: number
  分派单号: string
  排查原因: string
  整改班组: string
  status: string
  accidents: {
    accident_id: number
    事故类型: string
    原因: string
    整改责任人: string
    status: string
    排查结果?: string
    superseded?: boolean
  }[]
  accident_ids: number[]
}

export type DispatchBatch = {
  id: number
  分派单号: string
  status: string
  整改班组: string
  批次键?: string
  item_count: number
  事故数: number
  待受理事故数: number
  已执行事故数: number
  待核对原因数: number
  pending_cause_accident_ids?: number[]
  items: DispatchItem[]
  hazard_id?: number
  隐患单号?: string
}

export type BatchCreateResponse = {
  ok: boolean
  message: string
  retried?: boolean
  batch?: DispatchBatch
  results: DispatchResult[]
  受理结果?: DispatchResult[]
  pending_cause_accident_ids?: number[]
}

export type AcceptRow = {
  accident_id: number
  事故类型: string
  item_id: number
  分派单号: string
  原因: string
  整改责任人: string
  status: string
  已下达: boolean
  已受理: boolean
  已交接: boolean
  已执行: boolean
  验收资格: boolean
  已提请验收: boolean
  未受理: boolean
  未接到: boolean
  message: string
}

export type InvestigationRow = {
  id: number
  accident_id: number
  事故类型: string
  当前原因: string
  整改责任人: string
  原上报人: string
  status: string
  验收资格: boolean
  未受理: boolean
  待核对: boolean
  当前待查项: { 原因: string; 整改责任人: string; status: string } | null
  已执行排查: { 原因: string; 整改责任人: string; 排查结果: string; 执行时间: string }[]
  原因历史: {
    阶段: string
    更正前原因: string
    更正后原因: string
    原责任人: string
    新责任人: string
    更正时间: string
    保留前后责任: boolean
  }[]
}

export type ScopeResult = {
  ok: boolean
  accident_id: number
  事故类型: string
  事故状态: string
  原上报人: string
  原初步原因: string
  当前原因: string
  当前整改责任人: string
  当前状态: string
  分派单号: string
  验收资格: boolean
  当前待查项: { 原因: string; 整改责任人: string } | null
  负责范围: {
    batch_id: number
    item_id: number
    分派单号: string
    排查原因: string
    整改责任人: string
    整改班组: string
    status: string
    已留档: boolean
    当前: boolean
    排查结果: string
  }[]
  已执行排查: { 原因: string; 整改责任人: string; 排查结果: string; 执行时间: string }[]
  原因历史: InvestigationRow['原因历史']
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  if (!response.ok) throw new Error(`接口返回 ${response.status}，数据未更新`)
  const data = (await response.json()) as T & { ok?: boolean; message?: string }
  if (data && data.ok === false) throw new Error(data.message || '操作未成功')
  return data as T
}

export function dispatchBatch(payload: {
  accident_ids: number[]
  整改班组: string
  原因明细?: Record<string, string>
  待核对事故?: number[]
  批次键?: string
  备注说明?: string
}): Promise<BatchCreateResponse> {
  return json('/api/accident-dispatch/batches', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function retryBatch(batchId: number): Promise<BatchCreateResponse> {
  return json(`/api/accident-dispatch/batches/${batchId}/retry`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

export function listBatches(): Promise<{ items: DispatchBatch[]; total: number }> {
  return json('/api/accident-dispatch/batches')
}

export function batchResults(batchId: number): Promise<{
  ok: boolean
  batch: DispatchBatch
  results: AcceptRow[]
  summary: {
    total: number
    未接到: number
    已交接: number
    已执行: number
    待核对: number
  }
}> {
  return json(`/api/accident-dispatch/batches/${batchId}/results`)
}

export function batchEligibility(batchId: number): Promise<{
  ok: boolean
  验收资格: AcceptRow[]
  未接到: AcceptRow[]
  未办结: AcceptRow[]
  can_request_verification: boolean
}> {
  return json(`/api/accident-dispatch/batches/${batchId}/eligibility`)
}

export function itemAction(itemId: number, action: string): Promise<{
  ok: boolean
  message: string
  results: DispatchResult[]
}> {
  return json(`/api/accident-dispatch/items/${itemId}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
}

export function accidentAction(
  itemId: number,
  accidentId: number,
  action: string,
  result = '',
): Promise<{ ok: boolean; message: string; status: string }> {
  return json(`/api/accident-dispatch/items/${itemId}/accidents/${accidentId}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, 排查结果: result }),
  })
}

export function correctCause(
  accidentId: number,
  payload: { 更正原因: string; 整改责任人?: string; 核对人?: string; 说明?: string },
): Promise<{
  ok: boolean
  mode: string
  message: string
  previous: Record<string, unknown>
  current: Record<string, unknown>
}> {
  return json(`/api/accident-dispatch/accidents/${accidentId}/correct-cause`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function accidentScope(accidentId: number): Promise<ScopeResult> {
  return json(`/api/accident-dispatch/accidents/${accidentId}/scope`)
}

export function investigationList(params: {
  status?: string
  accident_id?: number
} = {}): Promise<{ items: InvestigationRow[]; total: number }> {
  const query = new URLSearchParams()
  if (params.status) query.set('status', params.status)
  if (params.accident_id) query.set('accident_id', String(params.accident_id))
  return json(`/api/accident-dispatch/investigations?${query.toString()}`)
}

export function requestVerification(batchId: number): Promise<{
  ok: boolean
  message: string
  verification: {
    登记编号: string
    验收范围: number[]
    真实下达范围: number[]
    scope_complete: boolean
  }
  scope: AcceptRow[]
  not_ready: AcceptRow[]
}> {
  return json(`/api/accident-dispatch/batches/${batchId}/request-verification`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}
