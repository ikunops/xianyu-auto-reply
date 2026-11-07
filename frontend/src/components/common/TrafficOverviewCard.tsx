/**
 * 流量看板：近7天浏览 TOP 商品 + 近14天浏览趋势 + 近7天成交概览。
 * 数据源：xy_item_stats_daily（每日采集的浏览/想要/收藏）+ 数据罗盘成交概览。
 */
import { useEffect, useState } from 'react'
import {
  ResponsiveContainer, LineChart, Line,
  XAxis, YAxis, CartesianGrid, Tooltip,
} from 'recharts'
import { Eye } from 'lucide-react'
import { TrendingUp, RefreshCw, Flame } from 'lucide-react'
import { getTrafficOverview, getSellerPaySummary, getAccountDetails, type TrafficOverview } from '@/api/accounts'
import { useUIStore } from '@/store/uiStore'

function ChartTip({ active, payload, label }: {
  active?: boolean
  payload?: Array<{ dataKey: string; value: number }>
  label?: string
}) {
  if (!active || !payload || !payload.length) return null
  const browse = payload.find(p => p.dataKey === 'browse')?.value ?? 0
  const want = payload.find(p => p.dataKey === 'want')?.value ?? 0
  return (
    <div className="bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-600 rounded-lg shadow-lg px-3 py-2 text-sm">
      <p className="text-slate-500 dark:text-slate-400 mb-1">{label}</p>
      <p className="font-semibold text-blue-600 dark:text-blue-400">浏览 {browse}</p>
      <p className="text-emerald-600 text-xs">想要 {want}</p>
    </div>
  )
}

export function TrafficOverviewCard() {
  const { addToast } = useUIStore()
  const [loading, setLoading] = useState(true)
  const [data, setData] = useState<TrafficOverview | null>(null)
  const [pay, setPay] = useState<{ payAmt?: string | number; payOrdCnt?: string | number } | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const [ov, accounts] = await Promise.all([
        getTrafficOverview(),
        getAccountDetails().catch(() => []),
      ])
      setData(ov)
      // 成交概览：取第一个有 Cookie 的账号（数据罗盘是账号级接口）
      const first = (accounts as Array<{ id: number }>)[0]
      if (first?.id) {
        setPay(await getSellerPaySummary(first.id))
      }
    } catch {
      addToast({ type: 'error', message: '加载流量看板失败' })
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const fmtPay = (v?: string | number) => {
    const n = typeof v === 'string' ? parseFloat(v) : v
    return typeof n === 'number' && !isNaN(n) ? `¥${n.toFixed(2)}` : '-'
  }

  return (
    <div className="vben-card">
      <div className="vben-card-header flex items-center justify-between">
        <h2 className="vben-card-title flex items-center gap-2">
          <TrendingUp className="w-4 h-4 text-emerald-500" />
          流量看板
        </h2>
        <button onClick={load} disabled={loading} className="btn-ios-secondary flex items-center gap-1 text-sm">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          刷新
        </button>
      </div>
      <div className="vben-card-body space-y-5">
        {/* 成交概览 */}
        <div className="grid grid-cols-2 gap-4">
          <div className="text-center p-4 bg-emerald-50 dark:bg-emerald-900/20 rounded-xl">
            <p className="text-2xl font-bold text-emerald-600">{pay ? fmtPay(pay.payAmt) : '—'}</p>
            <p className="text-xs text-slate-500 mt-1">近7天成交金额（主账号）</p>
          </div>
          <div className="text-center p-4 bg-blue-50 dark:bg-blue-900/20 rounded-xl">
            <p className="text-2xl font-bold text-blue-600">{pay ? (pay.payOrdCnt ?? '—') : '—'}</p>
            <p className="text-xs text-slate-500 mt-1">近7天成交订单</p>
          </div>
        </div>

        {/* 浏览趋势 */}
        {loading ? (
          <div className="flex justify-center py-10">
            <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500" />
          </div>
        ) : !data?.browse_trend?.length ? (
          <p className="text-sm text-slate-400 text-center py-6">
            浏览数据还在积累中（stats_daily 任务每天采集一次，明天起有完整曲线）
          </p>
        ) : (
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data.browse_trend}>
                <CartesianGrid strokeDasharray="3 3" strokeOpacity={0.3} />
                <XAxis dataKey="date" fontSize={12} tickLine={false} />
                <YAxis fontSize={12} tickLine={false} allowDecimals={false} />
                <Tooltip content={<ChartTip />} />
                <Line type="monotone" dataKey="browse" stroke="#3D8BFF" strokeWidth={2} dot={false} name="浏览" />
                <Line type="monotone" dataKey="want" stroke="#2ECC8F" strokeWidth={2} dot={false} name="想要" />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}

        {/* TOP 商品榜 */}
        {data?.top_items?.length ? (
          <div>
            <p className="text-sm font-semibold text-slate-600 dark:text-slate-300 mb-2 flex items-center gap-1">
              <Flame className="w-4 h-4 text-orange-500" />
              近7天浏览 TOP 商品
            </p>
            <div className="space-y-1.5">
              {data.top_items.map((it, i) => (
                <div key={it.item_id} className="flex items-center gap-3 text-sm">
                  <span className={`w-6 h-6 flex-none rounded-md flex items-center justify-center text-xs font-bold ${
                    i < 3 ? 'bg-orange-100 text-orange-600' : 'bg-slate-100 dark:bg-slate-700 text-slate-400'
                  }`}>
                    {i + 1}
                  </span>
                  <span className="flex-1 truncate text-slate-600 dark:text-slate-300" title={it.title}>
                    {it.title}
                  </span>
                  <span className="flex-none flex items-center gap-1 text-slate-400 text-xs">
                    <Eye className="w-3.5 h-3.5" />
                    {it.browse}
                  </span>
                  <span className="flex-none text-emerald-500 text-xs w-12 text-right">想要{it.want}</span>
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </div>
    </div>
  )
}
