export type Account = { id: number; name: string; admin: boolean; temporary: boolean }
export type Limits = { build: number; ci: number }
export type Suite = {
  name: string
  label?: string
  description?: string
  group?: string
  type?: 'pytest' | 'python' | 'bash'
  path?: string
  targets?: string[]
  keyword?: string
  markers?: string
}
export function entryPoints(s: Suite) {
  const paths = s.targets || (s.path ? [s.path] : [])
  return [...paths, ...(s.markers ? ['-m ' + s.markers] : []), ...(s.keyword ? ['-k ' + s.keyword] : [])]
}
export type Counts = Partial<Record<'passed' | 'failed' | 'skipped' | 'error', number>>
export type Metric = {
  method: string
  device_us: number
  wall_us: number
  exclusive: boolean
  samples: number
}
export type Group = Counts & {
  last?: { node: string; result: string; seconds?: number }
  collected?: number
  enabled?: string[]
  current?: string
  case_started?: number
  metrics?: Record<string, Metric>
}
export interface Run {
  id: string
  build_id?: string
  started: number
  ended?: number
  actor?: string
  status: string
  stage: string
  suite?: string
  steps: Record<string, number>
  queue: 'build' | 'ci'
  trigger: string
  baseline?: string
  test?: boolean
  complete: boolean
  experimental?: boolean
  case_path?: string
  ir?: string
  ta?: string
  branches?: Record<"ir" | "ta", string>
  ir_pr?: number
  ta_pr?: number
  source?: string
  obs?: string
  inputs: Suite[]
  suites: Record<string, Group>
  counts: Counts
  chip?: string
  device: number
  artifact?: { sha256: string; size: number }
  wheel?: string
  compiler?: string
  problem?: { category: string; hint: string; evidence: string }
  [key: `suite-${string}`]: string | undefined
}
export interface Dashboard {
  machines: Partial<Record<'builder' | 'runner', Machine>>
  tails: Record<string, string>
  runs: Run[]
  daily: string | null
  limits: Limits
  user: Account
  catalog: Suite[]
  defaults: string[]
  daily_suites?: string[]
  mode: "ssh" | "bridge" | "local"
  branches: Record<"ir" | "ta", string>
  builder: string
  runner: string
  relay: boolean
}
export type Case = {
  id: string
  result: string
  listed?: boolean
  change?: string
  seconds?: number
  detail?: string
  category?: string
  hint?: string
  related?: string
}
export type Details = { run: Run; cases: Case[]; tail: string }
export type Action = 'build' | 'daily' | 'replay' | 'environment'
export const stamp = (seconds: number) =>
  new Date(seconds * 1000).toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' })
export const duration = (seconds: number) =>
  seconds < 60
    ? Math.max(0, Math.floor(seconds)) + ' 秒'
    : Math.floor(seconds / 60) + ' 分 ' + Math.floor(seconds % 60) + ' 秒'
export const formal = (r: Run) =>
  !r.ir_pr &&
  !r.ta_pr &&
  !r.experimental &&
  !r.case_path &&
  !['check', 'probe'].includes(r.trigger) &&
  r.test !== false
export const branch = (r: Run, key: 'ir' | 'ta') => {
  const pr = key === 'ir' ? r.ir_pr : r.ta_pr
  return pr ? (key === 'ir' ? '!' : '#') + pr : r.branches?.[key] ?? '主线'
}
export const total = (r: Run) => Object.values(r.suites).reduce((n, g) => n + (g.collected || 0), 0)
export const names: Record<string, string> = {
  built: '已出包',
  passed: '通过',
  failed: '失败',
  error: '异常',
  running: '执行中',
  queued: '排队',
  skipped: '跳过',
}
export const stages: Record<string, string> = {
  fetch: '获取源码',
  compiler: 'NPU-IR',
  wheel: 'TA 打包',
  cases: '准备测试',
  transfer: '传输制品',
  verify: '设备校验',
  tests: '执行回归',
}
export const trigger: Record<string, string> = {
  daily: '定时',
  web: '网页',
  cli: '脚本',
  probe: '兼容性实验',
  check: '构建预检',
}
export function status(r: Run) {
  if (r.status === 'running') return r.queue === 'ci' ? '回归中' : '出包中'
  if (r.status === 'queued') return r.queue === 'ci' ? '待回归' : '待出包'
  if (r.problem?.category === '任务中断') return '已中断'
  const failures: Record<string, string> = {
    fetch: '拉取失败',
    compiler: '构建失败',
    wheel: '构建失败',
    cases: '准备失败',
    transfer: '传输失败',
    verify: '校验失败',
    tests: '未完成',
  }
  return r.status === 'error' ? failures[r.stage] || '异常' : names[r.status]
}
export function diff(r: Run, old?: Run) {
  if (!old?.complete || !formal(old) || !r.complete || r.trigger === 'probe' || r.experimental || r.case_path)
    return null
  const key = (run: Run) =>
    run.inputs
      .map((s) => s.name)
      .sort()
      .join(',')
  return key(r) === key(old) ? (r.counts.passed || 0) - (old.counts.passed || 0) : null
}
export const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
export async function api<T = unknown>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(
    '/api/' + path,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'X-TLA-CI': '1', 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
  )
  if (response.status === 401 && path !== 'login') location.replace('/account')
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) throw new Error(data?.error || '请求失败 · ' + response.status)
  return data
}
export type Machine = {
  at: number
  cpu?: number
  cores?: number
  used?: number
  total?: number
  load?: number
  health?: string
  device?: number
  utilization?: number
  online?: boolean
  unavailable?: boolean
  transferred?: number
  job?: string
}
export function readableLog(log: string) {
  return log
    .split('\n')
    .map((line) => {
      if (!line.startsWith('@@ event ')) return line
      try {
        const event = JSON.parse(line.slice(9))
        if (event.current) return '执行  ' + event.current
        if (event.node)
          return (
            (names[event.result] || event.result) +
            '  ' +
            event.node +
            '  ' +
            (event.seconds || 0).toFixed(2) +
            ' s' +
            (event.detail && ['failed', 'error'].includes(event.result) ? '\n' + event.detail : '')
          )
        if (event.collected !== undefined) return '收集  ' + event.collected + ' 条用例'
      } catch {
        /* A tail may begin or end inside an event. */
      }
      return line
    })
    .join('\n')
}
