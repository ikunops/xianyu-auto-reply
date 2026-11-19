/**
 * 批量发布页面
 *
 * 功能：
 * 1. 选择多个闲鱼账号
 * 2. 从素材库选择多条素材
 * 3. 提交批量发布任务（后台异步执行）
 * 4. 轮询任务进度，展示完成状态
 */
import { Fragment, useState, useEffect, useRef, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { motion } from 'framer-motion'
import { Layers, CheckCircle, XCircle, Clock, Play, Loader2 } from 'lucide-react'
import { useUIStore } from '@/store/uiStore'
import { publishBatch, getBatchStatus, getMaterials, previewGroupAssign, type ProductMaterial, type BatchAccountStatus, type GroupPreviewData } from '@/api/productPublish'
import { getAccountDetails } from '@/api/accounts'
import { mediaUrl } from '@/utils/mediaUrl'

interface BatchProgress {
  batch_id: string
  total: number
  success: number
  failed: number
  publishing: number
  pending: number
  finished: boolean
  account_statuses: BatchAccountStatus[]
  current?: {
    account_id: string
    title: string
    material_id: number | null
    stage: string
    stage_at: string | null
    elapsed_seconds: number | null
  } | null
  failures?: { account_id: string; title: string; error_message: string; at?: string; stage?: string; stage_at?: string }[]
  started_at?: number | null
  elapsed_seconds?: number | null
  est_total_seconds?: number | null
  next_wait_seconds?: number | null
  next_wait_reason?: 'item' | 'rest' | null
}

const STAGE_LABELS: Record<string, string> = {
  prepare: '打开发布页',
  content: '填内容',
  category: '选分类',
  fields: '价格库存',
  address: '所在地',
  submit: '提交',
}
const stageLabelOf = (key?: string) => (key ? STAGE_LABELS[key] || key : '未记录节点')

// sessionStorage 键名：保存进行中的 batch_id
const BATCH_ID_STORAGE_KEY = 'batch_publish_active_batch_id'

export function BatchPublish() {
  const { addToast } = useUIStore()
  // 支持从商品列表的「重新发布」带参进入：?account=<账号>&material=<素材ID>
  const [searchParams] = useSearchParams()
  const [accounts, setAccounts] = useState<any[]>([])
  const [materials, setMaterials] = useState<ProductMaterial[]>([])
  const [selectedAccounts, setSelectedAccounts] = useState<Set<string>>(() => {
    const acc = searchParams.get('account')
    return acc ? new Set([acc]) : new Set<string>()
  })
  const [selectedMaterials, setSelectedMaterials] = useState<Set<number>>(() => {
    const mat = Number(searchParams.get('material') || '')
    return mat ? new Set([mat]) : new Set<number>()
  })
  const [loadingAccounts, setLoadingAccounts] = useState(true)
  const [loadingMaterials, setLoadingMaterials] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [progress, setProgress] = useState<BatchProgress | null>(null)
  const pollingRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const [materialSearch, setMaterialSearch] = useState('')
  const accountNameMap = new Map(accounts.map((account: any) => [account.id, account.note || account.id]))

  const getSyncStatusLabel = (status: BatchAccountStatus['sync_status']) => {
    if (status === 'success') return '已成功'
    if (status === 'failed') return '失败'
    if (status === 'running') return '获取中'
    if (status === 'skipped') return '未触发'
    if (status === 'unknown') return '状态未知'
    return '待执行'
  }

  const getSyncStatusClassName = (status: BatchAccountStatus['sync_status']) => {
    if (status === 'success') return 'badge-success'
    if (status === 'failed') return 'badge-danger'
    if (status === 'running') return 'badge-info'
    if (status === 'skipped') return 'badge-warning'
    if (status === 'unknown') return 'badge-warning'
    return 'badge-secondary'
  }

  /** 清除 sessionStorage 中的 batch_id */
  const clearStoredBatchId = useCallback(() => {
    try { sessionStorage.removeItem(BATCH_ID_STORAGE_KEY) } catch { /* ignore */ }
  }, [])

  /** 保存 batch_id 到 sessionStorage */
  const storeBatchId = useCallback((batchId: string) => {
    try { sessionStorage.setItem(BATCH_ID_STORAGE_KEY, batchId) } catch { /* ignore */ }
  }, [])

  /** 启动轮询批量发布进度 */
  const startPolling = useCallback((batchId: string) => {
    // 避免重复启动
    if (pollingRef.current) clearInterval(pollingRef.current)
    pollingRef.current = setInterval(async () => {
      try {
        const res = await getBatchStatus(batchId)
        if (res.success) {
          setProgress(res.data)
          if (res.data.finished) {
            if (pollingRef.current) clearInterval(pollingRef.current)
            const syncFailedCount = res.data.account_statuses.filter(item => item.sync_status === 'failed').length
            const syncUnknownCount = res.data.account_statuses.filter(item => item.sync_status === 'unknown').length
            const syncProblemCount = syncFailedCount + syncUnknownCount
            addToast({
              type: res.data.failed === 0 && syncProblemCount === 0 ? 'success' : 'warning',
              message: syncFailedCount > 0
                ? `批量发布完成！成功 ${res.data.success} 条，失败 ${res.data.failed} 条，${syncFailedCount} 个账号自动获取商品失败`
                : syncUnknownCount > 0
                  ? `批量发布完成！成功 ${res.data.success} 条，失败 ${res.data.failed} 条，${syncUnknownCount} 个账号自动获取商品状态未知`
                  : `批量发布完成！成功 ${res.data.success} 条，失败 ${res.data.failed} 条`,
            })
          }
        } else {
          if (pollingRef.current) clearInterval(pollingRef.current)
          setProgress(null)
          addToast({ type: 'warning', message: res.message || '批量任务状态已失效，请重新提交任务' })
        }
      } catch { /* 静默处理轮询错误 */ }
    }, 3000)
  }, [addToast])

  useEffect(() => {
    getAccountDetails()
      .then(list => { setAccounts(list); setLoadingAccounts(false) })
      .catch(() => { setLoadingAccounts(false) })
    getMaterials(1, 1000)
      .then(res => { if (res.success) setMaterials(res.data.list); setLoadingMaterials(false) })
      .catch(() => { setLoadingMaterials(false) })

    // 恢复未完成的批量发布任务轮询
    try {
      const savedBatchId = sessionStorage.getItem(BATCH_ID_STORAGE_KEY)
      if (savedBatchId) {
        // 先查询一次状态，确认任务仍有效后再启动轮询
        getBatchStatus(savedBatchId).then(res => {
          if (res.success && !res.data.finished) {
            setProgress(res.data)
            startPolling(savedBatchId)
          } else if (res.success && res.data.finished) {
            // 任务已完成，显示最终状态
            setProgress(res.data)
          } else {
            // 任务已失效，清除缓存以便提交新任务
            clearStoredBatchId()
          }
        }).catch(() => { /* 查询失败，保留缓存下次再试 */ })
      }
    } catch { /* ignore */ }

    return () => { if (pollingRef.current) clearInterval(pollingRef.current) }
  }, [startPolling, clearStoredBatchId])

  /** 提交批量发布任务 */
  const handleSubmit = async () => {
    if (selectedAccounts.size === 0) { addToast({ type: 'warning', message: '请至少选择一个账号' }); return }
    if (selectedMaterials.size === 0) { addToast({ type: 'warning', message: '请至少选择一条素材' }); return }
    setSubmitting(true)
    try {
      const isGroup = publishMode === 'group'
      if (isGroup) {
        if (!groupPreview) { addToast({ type: 'warning', message: '请先选择素材组并等待预览加载' }); return }
        if (groupUnassigned.length > 0) {
          addToast({ type: 'warning', message: '有账号未分配变体，请在预览区为每个账号选择一个素材' }); return
        }
      }
      const res = await publishBatch({
        account_ids: Array.from(selectedAccounts),
        material_ids: isGroup && groupPreview ? groupPreview.variants.map(v => v.id) : Array.from(selectedMaterials),
        batch_size: batchSize,
        rest_seconds: batchSize > 0 ? restSeconds : 0,
        item_interval_seconds: itemIntervalSeconds,
        publish_mode: isGroup ? 'group' : 'matrix',
        account_material_map: isGroup ? groupAssignMap || undefined : undefined,
      })
      if (res.success) {
        addToast({ type: 'success', message: res.message || '批量发布任务已提交' })
        const batchId = res.data?.batch_id
        const totalCount = res.data?.total ?? 0
        const accountCount = selectedAccounts.size
        const materialCountPerAccount = accountCount > 0 ? Math.floor(totalCount / accountCount) : 0
        if (batchId) {
          storeBatchId(batchId)
          setProgress({
            batch_id: batchId,
            total: totalCount,
            success: 0,
            failed: 0,
            publishing: 0,
            pending: totalCount,
            finished: false,
            account_statuses: Array.from(selectedAccounts).map(accountId => ({
              account_id: accountId,
              total: materialCountPerAccount,
              success: 0,
              failed: 0,
              publishing: 0,
              pending: materialCountPerAccount,
              sync_status: 'pending',
              sync_message: '等待该账号发布完成后自动获取商品',
              sync_total_count: 0,
              sync_saved_count: 0,
            })),
          })
          startPolling(batchId)
        }
      } else {
        addToast({ type: 'error', message: res.message || '提交失败' })
      }
    } catch {
      addToast({ type: 'error', message: '网络错误，请重试' })
    } finally {
      setSubmitting(false)
    }
  }

  const toggleAccount = (id: string) => setSelectedAccounts(prev => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n })
  const toggleMaterial = (id: number) => setSelectedMaterials(prev => { const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n })
  const toggleAllAccounts = () => selectedAccounts.size === accounts.length ? setSelectedAccounts(new Set()) : setSelectedAccounts(new Set(accounts.map((a: any) => a.id)))
  const toggleAllMaterials = () => {
    const ids = filteredMaterials.map(m => m.id)
    const allSelected = ids.length > 0 && ids.every(id => selectedMaterials.has(id))
    if (allSelected) {
      setSelectedMaterials(prev => { const n = new Set(prev); ids.forEach(id => n.delete(id)); return n })
    } else {
      setSelectedMaterials(prev => { const n = new Set(prev); ids.forEach(id => n.add(id)); return n })
    }
  }

  const isPublishedOnSelected = (m: ProductMaterial) => {
    if (!m.published_accounts || selectedAccounts.size === 0) return false
    return m.published_accounts.some(accId => selectedAccounts.has(accId))
  }

  const filteredMaterials = materialSearch.trim()
    ? materials.filter(m => m.title.toLowerCase().includes(materialSearch.trim().toLowerCase()))
    : materials

  const unpublishedMaterials = filteredMaterials.filter(m => !isPublishedOnSelected(m))
  const selectUnpublishedOnly = () =>
    setSelectedMaterials(new Set(unpublishedMaterials.map(m => m.id)))
  const clearMaterials = () => setSelectedMaterials(new Set())
  const dupPairs = Array.from(selectedMaterials)
    .map(id => materials.find(m => m.id === id))
    .filter((m): m is ProductMaterial => !!m)
    .reduce(
      (sum, m) => sum + (m.published_accounts || []).filter(a => selectedAccounts.has(a)).length,
      0,
    )

  const total = selectedAccounts.size * selectedMaterials.size
  const [batchSize, setBatchSize] = useState(20)
  const [restSeconds, setRestSeconds] = useState(300)
  // 单条间隔：每条发布完成后等待的秒数，按条生效（不受是否凑满一批影响）
  const [itemIntervalSeconds, setItemIntervalSeconds] = useState(60)
  const STAGES: { key: string; label: string }[] = [
    { key: 'prepare', label: '打开发布页' },
    { key: 'content', label: '填内容' },
    { key: 'category', label: '选分类' },
    { key: 'fields', label: '价格库存' },
    { key: 'address', label: '所在地' },
    { key: 'submit', label: '提交' },
  ]
  const currentStageIndex = progress?.current
    ? STAGES.findIndex(s => s.key === progress.current!.stage)
    : -1
  const fmtDur = (sec: number) => {
    if (sec >= 3600) {
      const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60)
      return `${h}小时${m}分${sec % 60}秒`
    }
    return sec >= 60 ? `${Math.floor(sec / 60)}分${sec % 60}秒` : `${sec}秒`
  }


  // ==================== 素材组模式（一卡多变体按账号分发） ====================
  const [publishMode, setPublishMode] = useState<'matrix' | 'group'>('matrix')
  const [groupKey, setGroupKey] = useState('')
  const [groupPreview, setGroupPreview] = useState<GroupPreviewData | null>(null)
  const [groupLoading, setGroupLoading] = useState(false)
  const [groupOverride, setGroupOverride] = useState<Record<string, number>>({}) // account_id -> material_id

  // 已知的组：从素材列表聚合
  const knownGroups = (() => {
    const map = new Map<string, { count: number; sample: ProductMaterial }>()
    materials.forEach(m => {
      if (!m.group_key) return
      const cur = map.get(m.group_key)
      if (cur) cur.count += 1
      else map.set(m.group_key, { count: 1, sample: m })
    })
    return Array.from(map.entries()).map(([key, v]) => ({ key, count: v.count, sample: v.sample }))
  })()

  const loadGroupPreview = async (key: string) => {
    setGroupLoading(true)
    setGroupOverride({})
    try {
      const res = await previewGroupAssign(key)
      if (res.success && res.data) {
        setGroupPreview(res.data)
        // 后端默认分配落到 override 初值（允许用户在UI里改）
        const init: Record<string, number> = {}
        Object.entries(res.data.assignment || {}).forEach(([aid, v]) => { init[aid] = v.material_id })
        setGroupOverride(init)
      } else {
        addToast({ type: 'error', message: res.message || '预览失败' })
        setGroupPreview(null)
      }
    } catch {
      addToast({ type: 'error', message: '预览失败' })
      setGroupPreview(null)
    } finally {
      setGroupLoading(false)
    }
  }

  // 组模式切换时加载预览
  useEffect(() => {
    if (publishMode === 'group' && groupKey && !groupPreview) loadGroupPreview(groupKey)
    if (publishMode === 'matrix') { setGroupPreview(null); setGroupOverride({}) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [publishMode, groupKey])

  // 组模式实际提交的映射
  const groupAssignMap = (() => {
    if (!groupPreview) return null
    const map: Record<string, number[]> = {}
    selectedAccounts.forEach(aid => {
      const mid = groupOverride[aid]
      if (mid) map[aid] = [mid]
    })
    return map
  })()
  const groupTotal = publishMode === 'group' ? Object.values(groupAssignMap || {}).reduce((n, arr) => n + arr.length, 0) : 0
  const groupUnassigned = publishMode === 'group'
    ? Array.from(selectedAccounts).filter(aid => !groupAssignMap || !groupAssignMap[aid]?.length)
    : []

  const effTotal = publishMode === 'group' ? groupTotal : total
  const isDisabled = submitting || effTotal === 0
    || (publishMode === 'group' && (!groupPreview || groupUnassigned.length > 0))
    || (progress !== null && !progress.finished)

    // 预计总时长（发前静态估算）：单条间隔×(N-1) + 批间冷却×冷却次数；不含单条发布本身耗时
  const estTotalSeconds = (() => {
    if (total <= 0) return 0
    const n = Math.max(total - 1, 0)
    const restTimes = batchSize > 0 && restSeconds > 0 ? Math.floor(n / batchSize) : 0
    return itemIntervalSeconds * n + restSeconds * restTimes
  })()

  // 下条发布倒计时：以接口返回 next_wait_seconds + 本地接收时刻为基点逐秒递减，下次轮询校正
  const [waitLeft, setWaitLeft] = useState<number | null>(null)
  const waitBaseRef = useRef<{ serverLeft: number; at: number } | null>(null)
  useEffect(() => {
    if (progress?.next_wait_seconds != null && progress.next_wait_seconds > 0) {
      waitBaseRef.current = { serverLeft: progress.next_wait_seconds, at: Date.now() }
      setWaitLeft(progress.next_wait_seconds)
    } else if (progress?.finished || progress?.next_wait_seconds === null) {
      waitBaseRef.current = null
      setWaitLeft(null)
    }
  }, [progress?.next_wait_seconds, progress?.finished])
  useEffect(() => {
    if (waitBaseRef.current == null) return
    const t = setInterval(() => {
      const b = waitBaseRef.current
      if (!b) return
      const left = b.serverLeft - Math.floor((Date.now() - b.at) / 1000)
      setWaitLeft(left > 0 ? left : 0)
    }, 1000)
    return () => clearInterval(t)
  }, [waitBaseRef.current?.at])

  return (
    <div className="space-y-3 sm:space-y-4">
      {/* 标题栏 */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="page-title">批量发布</h1>
          <p className="page-description">多账号  多素材并发发布，提升发布效率</p>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">
            批量发布时会忽略素材库中填写的宝贝所在地，统一从随机地址库自动分配地址。
          </p>
        </div>
        <div className="text-sm text-slate-500 bg-slate-100 dark:bg-slate-800 px-3 py-1.5 rounded-lg">
          {selectedAccounts.size} 账号&nbsp;
          {publishMode === 'group'
            ? (<>素材组 <b>{groupKey || '未选择'}</b> =&nbsp;
               <span className="font-semibold text-blue-600 dark:text-blue-400">{groupTotal} 次发布</span>
               {groupUnassigned.length > 0 && <span className="text-amber-500">（{groupUnassigned.length} 个账号未分配）</span>}</>)
            : (<>{selectedMaterials.size} 素材 =&nbsp;
               <span className="font-semibold text-blue-600 dark:text-blue-400">{total} 次发布</span></>)}
          {dupPairs > 0 && (
            <span className="block mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              其中 {dupPairs} 次该账号已上架过
            </span>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {/* 账号选择 */}
        <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} className="vben-card">
          <div className="vben-card-header">
            <h2 className="vben-card-title">选择账号</h2>
            <button className="text-sm text-blue-500 hover:underline" onClick={toggleAllAccounts}>
              {selectedAccounts.size === accounts.length && accounts.length > 0 ? '取消全选' : '全选'}
            </button>
          </div>
          <div className="vben-card-body">
            {loadingAccounts ? (
              <div className="flex justify-center py-8"><Loader2 className="w-8 h-8 animate-spin text-blue-500" /></div>
            ) : accounts.length === 0 ? (
              <p className="text-center text-slate-400 py-8">暂无账号，请先添加账号</p>
            ) : (
              <div className="space-y-1 max-h-72 overflow-y-auto">
                {accounts.map((a: any) => {
                  const checked = selectedAccounts.has(a.id)
                  return (
                    <label key={a.id} className={`flex items-center gap-3 p-2.5 rounded-lg cursor-pointer transition-colors ${checked ? 'bg-blue-50 dark:bg-blue-900/20' : 'hover:bg-slate-50 dark:hover:bg-slate-700'}`}>
                      <input type="checkbox" className="w-4 h-4 text-blue-600 rounded accent-blue-500"
                        checked={checked} onChange={() => toggleAccount(a.id)} />
                      <div className="flex-1 min-w-0">
                        <p className="text-sm font-medium truncate text-slate-800 dark:text-slate-100">
                          {a.note || a.id}
                        </p>
                        {a.note && <p className="text-xs text-slate-400 truncate">{a.id}</p>}
                      </div>
                      {a.enabled !== false && <span className="badge-success flex-shrink-0">启用</span>}
                    </label>
                  )
                })}
              </div>
            )}
          </div>
        </motion.div>

        {/* 素材选择 */}
        <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.05 }} className="vben-card">
          <div className="vben-card-header">
            <h2 className="vben-card-title">选择素材</h2>
        <div className="flex items-center gap-2 mb-3 text-sm">
          <span className="text-slate-500">发布方式：</span>
          <button
            className={'px-3 py-1 rounded-lg border ' + (publishMode === 'matrix' ? 'bg-blue-500 text-white border-blue-500' : 'border-slate-300 dark:border-slate-600 text-slate-600 dark:text-slate-300')}
            onClick={() => setPublishMode('matrix')}
          >常规（每账号发全部素材）</button>
          <button
            className={'px-3 py-1 rounded-lg border ' + (publishMode === 'group' ? 'bg-purple-500 text-white border-purple-500' : 'border-slate-300 dark:border-slate-600 text-slate-600 dark:text-slate-300')}
            onClick={() => setPublishMode('group')}
          >按组分发（每账号一个变体）</button>
        </div>
        {publishMode === 'group' && (
          <div className="mb-3 space-y-3">
            <label className="block">
              <span className="text-sm text-slate-600 dark:text-slate-300">素材组（卡券多变体）</span>
              <select
                className="input-ios mt-1 w-full"
                value={groupKey}
                onChange={e => { setGroupKey(e.target.value); setGroupPreview(null) }}
              >
                <option value="">— 选择组 —</option>
                {knownGroups.map(g => (
                  <option key={g.key} value={g.key}>{g.key} · {g.sample.title.slice(0, 36)}（{g.count} 个变体）</option>
                ))}
              </select>
            </label>
            {groupLoading && <p className="text-sm text-slate-400">预览加载中...</p>}
            {groupPreview && (
              <div className="border border-slate-200 dark:border-slate-700 rounded-xl overflow-hidden">
                <table className="w-full text-sm">
                  <thead className="bg-slate-50 dark:bg-slate-800">
                    <tr>
                      <th className="text-left px-3 py-2">账号</th>
                      {groupPreview.variants.map(v => (
                        <th key={v.id} className="px-3 py-2 whitespace-nowrap">
                          #{v.id} ¥{v.price}
                          <span className="block text-xs text-slate-400 max-w-40 truncate">{v.title.slice(-14)}</span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {Array.from(selectedAccounts).map(aid => {
                      const acc = groupPreview.accounts.find(a => a.account_id === aid)
                      return (
                        <tr key={aid} className="border-t border-slate-100 dark:border-slate-800">
                          <td className="px-3 py-2 whitespace-nowrap">{acc?.account_name || aid}</td>
                          {groupPreview.variants.map(v => {
                            const st = groupPreview.matrix[aid]?.[String(v.id)] || { onsale: false, published: false }
                            const picked = groupOverride[aid] === v.id
                            return (
                              <td key={v.id} className="px-2 py-2 text-center">
                                <button
                                  onClick={() => setGroupOverride(o => ({ ...o, [aid]: v.id }))}
                                  className={'px-3 py-1.5 rounded-lg border text-xs ' + (picked ? 'bg-purple-500 text-white border-purple-500' : st.onsale ? 'border-red-300 text-red-400 line-through cursor-not-allowed' : st.published ? 'border-amber-300 text-amber-500' : 'border-slate-300 dark:border-slate-600 text-slate-600 dark:text-slate-300 hover:border-purple-400')}
                                  disabled={st.onsale}
                                  title={st.onsale ? '该账号正在售此变体，不能重复发' : st.published ? '发过但已下架，可复用' : '未发过'}
                                >
                                  {picked ? '✓ 已选' : st.onsale ? '在售' : st.published ? '发过' : '可选'}
                                </button>
                              </td>
                            )
                          })}
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
                <p className="text-xs text-slate-400 px-3 py-2">
                  红色=在售中（禁选）· 黄色=发过已下架（可复用）· 点击单元格为该账号指定变体；变体不足时会出现未分配账号。
                </p>
              </div>
            )}
          </div>
        )}
            <div className="flex items-center gap-3">
              <button className="text-sm text-blue-500 hover:underline" onClick={toggleAllMaterials}>
                {selectedMaterials.size === filteredMaterials.length && filteredMaterials.length > 0 ? '取消全选' : '全选'}
              </button>
              <button
                className="text-sm text-blue-500 hover:underline disabled:text-slate-400 disabled:no-underline disabled:cursor-not-allowed"
                onClick={selectUnpublishedOnly}
                disabled={selectedAccounts.size === 0 || unpublishedMaterials.length === 0}
                title={selectedAccounts.size === 0 ? '请先选择账号' : '只选在所选账号上都还没上架过的素材'}
              >
                全选未上架（{unpublishedMaterials.length}）
              </button>
              <button
                className="text-sm text-blue-500 hover:underline disabled:text-slate-400 disabled:no-underline disabled:cursor-not-allowed"
                onClick={clearMaterials}
                disabled={selectedMaterials.size === 0}
              >
                清空（{selectedMaterials.size}）
              </button>
            </div>
          </div>
          <div className="vben-card-body">
            <input
              className="input-ios w-full mb-2"
              placeholder="搜索素材标题..."
              value={materialSearch}
              onChange={e => setMaterialSearch(e.target.value)}
            />
            {loadingMaterials ? (
              <div className="flex justify-center py-8"><Loader2 className="w-8 h-8 animate-spin text-blue-500" /></div>
            ) : filteredMaterials.length === 0 ? (
              <p className="text-center text-slate-400 py-8">{materials.length === 0 ? '素材库为空，请先在「素材库」页面添加素材' : '没有匹配的素材'}</p>
            ) : (
              <div className="space-y-1 max-h-72 overflow-y-auto">
                {filteredMaterials.map(m => {
                  const checked = selectedMaterials.has(m.id)
                  const alreadyPub = isPublishedOnSelected(m)
                  return (
                    <label key={m.id} className={`flex items-center gap-3 p-2.5 rounded-lg cursor-pointer transition-colors ${checked ? 'bg-blue-50 dark:bg-blue-900/20' : 'hover:bg-slate-50 dark:hover:bg-slate-700'}`}>
                      <input type="checkbox" className="w-4 h-4 text-blue-600 rounded accent-blue-500"
                        checked={checked} onChange={() => toggleMaterial(m.id)} />
                      {m.images?.[0] ? (
                        <img src={mediaUrl(m.images[0])} alt={m.title} className="w-10 h-10 object-cover rounded-lg flex-shrink-0" />
                      ) : (
                        <div className="w-10 h-10 bg-slate-100 dark:bg-slate-700 rounded-lg flex items-center justify-center text-xs text-slate-400 flex-shrink-0">无图</div>
                      )}
                      <div className="flex-1 min-w-0">
                        <p className="text-sm font-medium truncate text-slate-800 dark:text-slate-100">{m.title}</p>
                        <p className="text-xs text-amber-600">{m.price}</p>
                        {alreadyPub && <span className="badge-warning flex-shrink-0 text-[10px]">该账号已上架</span>}
                      </div>
                    </label>
                  )
                })}
              </div>
            )}
          </div>
        </motion.div>
      </div>

      {/* 提交按钮 */}
      <div className="flex flex-wrap items-center justify-center gap-3">
        <label className="flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-300">
          每批
          <select
            className="input-ios !w-24 !py-1.5"
            value={batchSize}
            onChange={e => setBatchSize(Number(e.target.value))}
            disabled={isDisabled}
          >
            <option value={0}>不分批</option>
            <option value={10}>10 条</option>
            <option value={20}>20 条</option>
            <option value={50}>50 条</option>
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-300">
          批间冷却
          <input
            type="number"
            min={0}
            step={30}
            className="input-ios !w-24 !py-1.5"
            value={restSeconds}
            onChange={e => setRestSeconds(Math.max(0, Number(e.target.value) || 0))}
            disabled={isDisabled || batchSize === 0}
          />
          <span>秒</span>
        </label>
        <label className="flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-300">
          单条间隔
          <input
            type="number"
            min={0}
            step={30}
            className="input-ios !w-24 !py-1.5"
            value={itemIntervalSeconds}
            onChange={e => setItemIntervalSeconds(Math.max(0, Number(e.target.value) || 0))}
            disabled={isDisabled}
          />
          <span>秒</span>
        </label>
        {total > 0 && !(progress !== null && !progress.finished) && estTotalSeconds > 0 && (
          <span className="text-xs text-slate-500 dark:text-slate-400 self-center whitespace-nowrap">
            预计总时长约 <b className="text-blue-600 dark:text-blue-400">{fmtDur(estTotalSeconds)}</b>
            <span className="ml-1 opacity-75">（不含单条发布耗时）</span>
          </span>
        )}
        <button className="btn-ios-primary min-w-48" disabled={isDisabled} onClick={handleSubmit}>
          {submitting
            ? <><Loader2 className="w-4 h-4 animate-spin" />提交中...</>
            : <><Play className="w-4 h-4" />开始批量发布（{effTotal} 次）</>}
        </button>
        <div className="basis-full text-center text-xs text-slate-400">
          单条间隔：每条发完等待，按条生效；批间冷却：每发满 {batchSize > 0 ? batchSize : '—'} 条再额外等待。
          {batchSize > 0 && selectedMaterials.size > 0 && selectedMaterials.size < batchSize && (
            <span className="text-amber-500">
              {' '}当前选 {selectedMaterials.size} 条，不足一批，批间冷却不会触发，请用「单条间隔」控制节奏。
            </span>
          )}
        </div>
      </div>

      {/* 进度面板 */}
      {progress && (
        <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} className="vben-card">
          <div className="vben-card-header">
            <h2 className="vben-card-title"><Layers className="w-4 h-4" />发布进度</h2>
            <div className="ml-auto flex items-center gap-3 text-xs">
              {progress.est_total_seconds != null && progress.est_total_seconds > 0 && (
                <span className="text-slate-500 dark:text-slate-400">
                  预计 {fmtDur(progress.est_total_seconds)}
                </span>
              )}
              {progress.elapsed_seconds != null && !progress.finished && (
                <span className="text-slate-500 dark:text-slate-400">
                  已用时 <b className="text-slate-700 dark:text-slate-200">{fmtDur(progress.elapsed_seconds)}</b>
                </span>
              )}
              {waitLeft != null && waitLeft > 0 && !progress.finished && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-50 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-700">
                  <Clock className="w-3.5 h-3.5" />
                  下条发布 {waitLeft > 60 ? `${Math.floor(waitLeft / 60)}分${waitLeft % 60}秒` : `${waitLeft}秒`}后
                  {progress.next_wait_reason === 'rest' && '（批间冷却）'}
                </span>
              )}
              {progress.finished
                ? <span className="badge-success">已完成</span>
                : <Loader2 className="w-4 h-4 animate-spin text-blue-500" />}
            </div>
          </div>
          <div className="vben-card-body">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-4">
              {[
                { label: '总数', value: progress.total, icon: <Layers className="w-5 h-5" />, cls: 'stat-icon-primary' },
                { label: '成功', value: progress.success, icon: <CheckCircle className="w-5 h-5" />, cls: 'stat-icon-success' },
                { label: '失败', value: progress.failed, icon: <XCircle className="w-5 h-5" />, cls: 'stat-icon-warning' },
                { label: '进行中', value: progress.publishing + progress.pending, icon: <Clock className="w-5 h-5" />, cls: 'stat-icon-info' },
              ].map(item => (
                <div key={item.label} className="stat-card">
                  <div className={item.cls}>{item.icon}</div>
                  <div>
                    <div className="stat-value">{item.value}</div>
                    <div className="stat-label">{item.label}</div>
                  </div>
                </div>
              ))}
            </div>
            {progress.total > 0 && (
              <div className="mb-3">
                <div className="flex items-center w-full overflow-x-auto">
                  {STAGES.map((s, i) => {
                    const done = progress.finished || (currentStageIndex >= 0 && i < currentStageIndex)
                    const active = !progress.finished && i === currentStageIndex
                    return (
                      <Fragment key={s.key}>
                        {i > 0 && (
                          <span
                            className={
                              'h-px flex-1 min-w-3 ' +
                              (done || active
                                ? 'bg-blue-400 dark:bg-blue-600'
                                : 'bg-slate-300 dark:bg-slate-600')
                            }
                          />
                        )}
                        <span
                          className={
                            'shrink-0 whitespace-nowrap rounded-full px-3 py-1 text-xs border ' +
                            (done
                              ? 'bg-blue-50 dark:bg-blue-900/30 border-blue-300 dark:border-blue-700 text-blue-700 dark:text-blue-300'
                              : active
                                ? 'bg-white dark:bg-slate-900 border-blue-500 text-blue-600 dark:text-blue-400 ring-2 ring-blue-500/30'
                                : 'bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-400')
                          }
                        >
                          {s.label}
                        </span>
                      </Fragment>
                    )
                  })}
                </div>
                <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                  {progress.current ? (
                    <>
                      当前：{accountNameMap.get(progress.current.account_id) || progress.current.account_id}
                      {' · '}{progress.current.title}
                      {' · '}{STAGES.find(s => s.key === progress.current!.stage)?.label || progress.current.stage}
                      {progress.current.elapsed_seconds != null && <> · 已耗时 {fmtDur(progress.current.elapsed_seconds)}</>}
                    </>
                  ) : (
                    <>批次 ID：{progress.batch_id.slice(0, 8)}...</>
                  )}
                </p>
              </div>
            )}
            {!progress.finished && <p className="text-xs text-slate-400 mt-2">每 3 秒自动刷新进度</p>}
            {progress.account_statuses.length > 0 && (
              <div className="mt-4 border-t border-slate-200 dark:border-slate-700 pt-4">
                <div className="flex items-center justify-between gap-2 mb-3">
                  <h3 className="text-sm font-semibold text-slate-700 dark:text-slate-200">账号自动获取商品状态</h3>
                  <span className="text-xs text-slate-400">按账号展示发布后商品同步结果</span>
                </div>
                <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
                  {progress.account_statuses.map(accountStatus => {
                    const accountFailures = (progress.failures || []).filter(f => f.account_id === accountStatus.account_id)
                    const stageCounts = accountFailures.reduce<Record<string, number>>((acc, f) => {
                      const k = f.stage || 'unknown'
                      acc[k] = (acc[k] || 0) + 1
                      return acc
                    }, {})
                    return (
                    <div key={accountStatus.account_id} className="rounded-xl border border-slate-200 dark:border-slate-700 p-3 bg-slate-50/80 dark:bg-slate-800/60">
                      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
                        <div className="min-w-0">
                          <div className="text-sm font-medium text-slate-800 dark:text-slate-100 truncate">
                            {accountNameMap.get(accountStatus.account_id) || accountStatus.account_id}
                          </div>
                          <div className="text-xs text-slate-400 truncate">账号ID：{accountStatus.account_id}</div>
                        </div>
                        <span className={getSyncStatusClassName(accountStatus.sync_status)}>{getSyncStatusLabel(accountStatus.sync_status)}</span>
                      </div>
                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mt-3 text-xs">
                        <div className="rounded-lg bg-white dark:bg-slate-900 px-2.5 py-2">
                          <div className="text-slate-400">发布总数</div>
                          <div className="mt-1 font-semibold text-slate-700 dark:text-slate-100">{accountStatus.total}</div>
                        </div>
                        <div className="rounded-lg bg-white dark:bg-slate-900 px-2.5 py-2">
                          <div className="text-slate-400">发布成功</div>
                          <div className="mt-1 font-semibold text-emerald-600">{accountStatus.success}</div>
                        </div>
                        <div className="rounded-lg bg-white dark:bg-slate-900 px-2.5 py-2">
                          <div className="text-slate-400">发布失败</div>
                          <div className="mt-1 font-semibold text-amber-600">{accountStatus.failed}</div>
                        </div>
                        <div className="rounded-lg bg-white dark:bg-slate-900 px-2.5 py-2">
                          <div className="text-slate-400">待处理</div>
                          <div className="mt-1 font-semibold text-blue-600">{accountStatus.publishing + accountStatus.pending}</div>
                        </div>
                      </div>
                      <div className="mt-3 text-xs text-slate-500 dark:text-slate-300 break-all">{accountStatus.sync_message}</div>
                      {accountFailures.length > 0 && (
                        <div className="mt-2 space-y-1">
                          <div className="text-xs font-medium text-amber-700 dark:text-amber-300">
                            失败 {accountFailures.length} 条 · 卡在
                            {Object.entries(stageCounts)
                              .map(([k, n]) => ` ${stageLabelOf(k === 'unknown' ? undefined : k)} ${n} 条`)
                              .join(' /')}
                          </div>
                          {accountFailures.map((f, idx) => (
                            <div
                              key={idx}
                              className="rounded-lg bg-amber-50 dark:bg-amber-900/20 border border-amber-200 dark:border-amber-800 px-2.5 py-1.5 text-xs"
                            >
                              <span className="font-medium text-amber-700 dark:text-amber-300">{f.title}</span>
                              <span className="ml-1.5 rounded bg-amber-200/70 dark:bg-amber-800/60 px-1.5 py-0.5 text-[10px] text-amber-800 dark:text-amber-200 align-middle">
                                {stageLabelOf(f.stage)}
                              </span>
                              <span className="text-amber-600 dark:text-amber-400"> — {f.error_message}</span>
                            </div>
                          ))}
                        </div>
                      )}
                      {(accountStatus.sync_status === 'success' || accountStatus.sync_total_count > 0 || accountStatus.sync_saved_count > 0) && (
                        <div className="mt-2 text-xs text-slate-500 dark:text-slate-300">
                          已抓取 {accountStatus.sync_total_count} 件，入库 {accountStatus.sync_saved_count} 件
                        </div>
                      )}
                    </div>
                    )
                  })}
                </div>
              </div>
            )}
          </div>
        </motion.div>
      )}
    </div>
  )
}

export default BatchPublish