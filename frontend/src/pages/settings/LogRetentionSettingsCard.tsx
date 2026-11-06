import { useEffect, useState } from 'react'
import { Archive, Save } from 'lucide-react'
import { ButtonLoading } from '@/components/common/Loading'

const PRESETS = [0, 7, 15, 30, 90]
const PREFIX = '/api/v1/system-preferences'

/**
 * 日志保留设置卡片。
 *
 * 保留天数由 scheduler 的 log_retention_task 每日清理生效；
 * 发布/消息/风控/备份日志即使配置更短也至少保留 30 天（后端保护）。
 */
export function LogRetentionSettingsCard() {
  const [days, setDays] = useState<number>(30)
  const [saving, setSaving] = useState(false)
  const [loading, setLoading] = useState(true)
  const [msg, setMsg] = useState<string>('')

  const token = () => localStorage.getItem('auth_token') || ''

  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const res = await fetch(`${PREFIX}/log-retention`, {
          headers: { Authorization: `Bearer ${token()}` },
        })
        const json = await res.json()
        if (alive && json?.success && typeof json?.data?.days === 'number') {
          setDays(json.data.days)
        }
      } catch {
        /* 读取失败保持默认值 */
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  const save = async (value: number) => {
    setSaving(true)
    setMsg('')
    try {
      const res = await fetch(`${PREFIX}/log-retention`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token()}` },
        body: JSON.stringify({ days: value }),
      })
      const json = await res.json()
      if (json?.success) {
        setDays(value)
        setMsg('已保存，清理任务每天执行一次')
      } else {
        setMsg(json?.message || '保存失败')
      }
    } catch (e) {
      setMsg('保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="vben-card">
      <div className="vben-card-header flex items-center justify-between gap-3">
        <h2 className="vben-card-title">
          <Archive className="w-4 h-4 text-blue-500" />
          日志保留
        </h2>
        <button onClick={() => save(days)} disabled={saving || loading} className="btn-ios-primary">
          {saving ? <ButtonLoading /> : <Save className="w-4 h-4" />}
          保存
        </button>
      </div>
      <div className="vben-card-body space-y-4">
        <p className="text-sm text-slate-500 dark:text-slate-400">
          超过保留期的日志会被自动清理。发布日志、消息日志、风控日志、备份日志至少保留 30 天。
        </p>

        <div className="input-group">
          <label className="input-label">保留天数</label>
          <div className="flex flex-wrap items-center gap-2 mb-2">
            {PRESETS.map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => save(p)}
                disabled={saving || loading}
                className={`px-3 py-1.5 rounded-full text-sm border transition ${
                  days === p
                    ? 'bg-blue-500 text-white border-blue-500'
                    : 'bg-transparent border-slate-300 dark:border-slate-600 text-slate-600 dark:text-slate-300'
                }`}
              >
                {p === 0 ? '永久保留' : `${p} 天`}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <input
              type="number"
              min={0}
              max={3650}
              value={days}
              onChange={(e) => setDays(Math.max(0, Math.min(3650, Number(e.target.value) || 0)))}
              className="input-ios w-32"
            />
            <span className="text-sm text-slate-500">天（0 = 永久保留）</span>
          </div>
        </div>

        {msg ? (
          <p className={`text-sm ${msg.includes('失败') ? 'text-red-500' : 'text-green-600'}`}>{msg}</p>
        ) : null}
      </div>
    </div>
  )
}
