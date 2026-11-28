/**
 * 卡券管理页面
 * 
 * 功能：
 * 1. 展示所有卡券列表（分页）
 * 2. 支持启用/禁用卡券
 * 3. 支持删除卡券（单个和批量）
 * 4. 支持搜索过滤
 * 5. 界面风格与商品管理页面保持一致
 */
import { useState, useEffect } from 'react'
import {
  Ticket, RefreshCw, Trash2, Search, Power, PowerOff, Image,
  ChevronLeft, ChevronRight, CheckSquare, Square, Edit2, Copy, Eye, Plus, Link, Layers
} from 'lucide-react'
import { getCards, updateCard, deleteCard, batchDeleteCards, checkCardLinks, checkCardsLinksBatch, type CardData, type CardPaginatedResult } from '@/api/cards'
import { generateGroupVariants } from '@/api/productPublish'
import { useUIStore } from '@/store/uiStore'
import { useAuthStore } from '@/store/authStore'
import { PageLoading } from '@/components/common/Loading'
import { ConfirmModal } from '@/components/common/ConfirmModal'
import { CardDetailModal } from './CardDetailModal'
import { CardFormModal, cardToFormData, cardToCopyFormData, emptyCardFormData } from './CardFormModal'
import { CardItemRelationModal } from './CardItemRelationModal'

// 卡券类型标签（与发货配置一致）
const cardTypeLabels: Record<string, string> = {
  api: 'API',
  text: '文本',
  data: '批量',
  image: '图片',
}

// 卡券类型标签样式（与发货配置一致）
const cardTypeBadge: Record<string, string> = {
  api: 'badge-info',
  text: 'badge-success',
  data: 'badge-warning',
  image: 'badge-purple',
}

export function Cards() {
  const { addToast } = useUIStore()
  const { isAuthenticated, token, _hasHydrated } = useAuthStore()
  const [batchChecking, setBatchChecking] = useState(false)
  const [loading, setLoading] = useState(true)
  const [cards, setCards] = useState<CardData[]>([])
  const [total, setTotal] = useState(0)
  const [totalPages, setTotalPages] = useState(0)
  // 已应用的查询条件（仅在点「查询」或回车时更新，用于实际发起请求）
  const [searchText, setSearchText] = useState('')
  const [typeFilter, setTypeFilter] = useState<string>('')
  // 草稿状态：承接输入框/下拉的即时输入，不触发查询
  const [searchDraft, setSearchDraft] = useState('')
  const [typeDraft, setTypeDraft] = useState<string>('')
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const [deleteConfirm, setDeleteConfirm] = useState<{ open: boolean; card: CardData | null }>({ open: false, card: null })
  const [batchDeleteConfirm, setBatchDeleteConfirm] = useState(false)
  const [isImagePreviewOpen, setIsImagePreviewOpen] = useState(false)
  const [previewImageUrl, setPreviewImageUrl] = useState('')
  // 查看明细弹窗
  const [detailCard, setDetailCard] = useState<CardData | null>(null)
  // 编辑/复制弹窗
  const [showFormModal, setShowFormModal] = useState(false)
  const [editingCardId, setEditingCardId] = useState<number | null>(null)
  const [formInitialData, setFormInitialData] = useState(emptyCardFormData)

  // 关联商品弹窗
  const [relationCard, setRelationCard] = useState<CardData | null>(null)
  const [relationReadonly, setRelationReadonly] = useState(false)

  // 分页状态
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)

  // 加载卡券列表（后端分页）
  const loadCards = async (p?: number, ps?: number, s?: string, t?: string) => {
    if (!_hasHydrated || !isAuthenticated || !token) return
    const currentPage = p ?? page
    const currentPageSize = ps ?? pageSize
    const currentSearch = s ?? searchText
    const currentType = t ?? typeFilter
    try {
      setLoading(true)
      const result: CardPaginatedResult = await getCards({
        page: currentPage,
        page_size: currentPageSize,
        search: currentSearch || undefined,
        type: currentType || undefined,
      })
      setCards(result.list || [])
      setTotal(result.total || 0)
      setTotalPages(result.total_pages || 0)
    } catch {
      addToast({ type: 'error', message: '加载卡券列表失败' })
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadCards()
  }, [_hasHydrated, isAuthenticated, token])

  // 点击「查询」或搜索框回车：将草稿值应用为查询条件并从第 1 页加载
  const handleSearch = () => {
    setSearchText(searchDraft)
    setTypeFilter(typeDraft)
    setPage(1)
    loadCards(1, pageSize, searchDraft, typeDraft)
  }

  // 重置筛选：清空草稿与已应用条件，并从第 1 页重新加载
  const handleResetFilter = () => {
    setSearchDraft('')
    setTypeDraft('')
    setSearchText('')
    setTypeFilter('')
    setPage(1)
    loadCards(1, pageSize, '', '')
  }

  // 当前页数据即后端返回的列表
  const pagedCards = cards

  // 切换启用/禁用
  const handleToggleEnabled = async (card: CardData) => {
    if (!card.id) return
    try {
      await updateCard(String(card.id), { enabled: !card.enabled })
      addToast({ type: 'success', message: `卡券已${card.enabled ? '禁用' : '启用'}` })
      loadCards()
    } catch {
      addToast({ type: 'error', message: '操作失败' })
    }
  }

  // 删除卡券
  const handleDelete = async () => {
    if (!deleteConfirm.card?.id) return
    try {
      await deleteCard(String(deleteConfirm.card.id))
      addToast({ type: 'success', message: '卡券已删除' })
      setDeleteConfirm({ open: false, card: null })
      loadCards()
    } catch {
      addToast({ type: 'error', message: '删除失败' })
    }
  }

  // 验活单张卡券的网盘链接
  const handleCheckLinks = async (card: CardData) => {
    if (!card.id) return
    try {
      const result = await checkCardLinks(card.id)
      const status = (result as unknown as { data?: { status?: string } }).data?.status
      if (result.success && status === 'alive') {
        addToast({ type: 'success', message: `卡券 ${card.id} 链接有效` })
      } else if (result.success && (status === 'dead' || status === 'partial')) {
        addToast({ type: 'error', message: `卡券 ${card.id} 链接失效，请尽快更换（${result.message || ''}）` })
      } else {
        addToast({ type: 'warning', message: result.message || '验活未完成' })
      }
      await loadCards()
    } catch (error) {
      addToast({ type: 'error', message: '验活失败' })
    }
  }

  // 批量验活网盘链接
  const handleBatchCheckLinks = async () => {
    try {
      setBatchChecking(true)
      const ids = selectedIds.size > 0 ? Array.from(selectedIds).map((v) => Number(v)) : undefined
      const result = await checkCardsLinksBatch(ids)
      addToast({ type: result.success ? 'success' : 'error', message: result.message || '批量验活完成' })
      await loadCards()
    } catch (error) {
      addToast({ type: 'error', message: '批量验活失败' })
    } finally {
      setBatchChecking(false)
    }
  }

  // 批量删除
  const handleBatchDelete = async () => {
    try {
      await batchDeleteCards(Array.from(selectedIds))
      addToast({ type: 'success', message: `成功删除 ${selectedIds.size} 张卡券` })
      setSelectedIds(new Set())
      setBatchDeleteConfirm(false)
      loadCards()
    } catch {
      addToast({ type: 'error', message: '批量删除失败' })
    }
  }

  // 打开新建弹窗
  const openCreateModal = () => {
    setEditingCardId(null)
    setFormInitialData(emptyCardFormData)
    setShowFormModal(true)
  }

  // ==================== 生成多素材（一卡多变体） ====================
  const [genModalOpen, setGenModalOpen] = useState(false)
  const [genCardFilter, setGenCardFilter] = useState('')
  const [genSelected, setGenSelected] = useState<Set<number>>(new Set())
  const [genVariants, setGenVariants] = useState<{ template: string; title_suffix: string; price: string; remark: string }[]>([
    { template: 'f2', title_suffix: '', price: '', remark: '' },
  ])
  const [genSaving, setGenSaving] = useState(false)
  const [genProgress, setGenProgress] = useState<{ done: number; total: number; ok: number; fail: number } | null>(null)
  const [genAllCards, setGenAllCards] = useState<CardData[]>([])

  const GEN_TEMPLATES = [
    { key: 'f2', label: 'F2 红火促销' },
    { key: 'f3', label: 'F3 放射居中' },
    { key: 'f4', label: 'F4 黑金反色' },
    { key: 'f', label: 'F 斜切拼色' },
    { key: 'a', label: 'A 玄青鎏金' },
    { key: 'b', label: 'B 网盘清单' },
    { key: 'c', label: 'C 卡通贴纸' },
    { key: 'd', label: 'D 笔记手账' },
    { key: 'e', label: 'E 杂志极简' },
  ]

  const openGenModal = async () => {
    setGenModalOpen(true)
    setGenSelected(new Set())
    setGenVariants([
      { template: 'f2', title_suffix: '', price: '', remark: '' },
      { template: 'f3', title_suffix: '', price: '', remark: '' },
    ])
    setGenCardFilter('')
    try {
      const result: CardPaginatedResult = await getCards({ page: 1, page_size: 1000 })
      setGenAllCards(result.list || [])
    } catch { addToast({ type: 'error', message: '卡券全量加载失败' }) }
  }

  // 弹窗内的卡券过滤（按名称/描述）
  const genFilteredCards = genAllCards.filter((c): c is CardData & { id: number } => c.id != null && (
    !genCardFilter.trim() ||
    (c.name || '').toLowerCase().includes(genCardFilter.trim().toLowerCase()) ||
    (c.description || '').toLowerCase().includes(genCardFilter.trim().toLowerCase())))
  const genAllPicked = genFilteredCards.length > 0 && genFilteredCards.every(c => genSelected.has(c.id))

  const toggleGenCard = (id: number) => setGenSelected(prev => {
    const n = new Set(prev)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })
  const toggleGenAll = () => {
    if (genAllPicked) setGenSelected(new Set())
    else setGenSelected(new Set(genFilteredCards.map(c => c.id)))
  }

  const handleGenerate = async () => {
    if (genSelected.size === 0) { addToast({ type: 'error', message: '请至少选择一张卡券' }); return }
    const variants = genVariants.map(v => ({
      template: v.template,
      title_suffix: v.title_suffix.trim(),
      price: v.price ? Number(v.price) : undefined,
      remark: v.remark.trim() || undefined,
    }))
    setGenSaving(true)
    setGenProgress({ done: 0, total: genSelected.size, ok: 0, fail: 0 })
    try {
      // 逐张串行渲染（每变体几十秒），实时回写进度；结束 toast 口径按「张」计
      const total = genSelected.size
      let okCards = 0, failCards = 0, done = 0
      const failedIds: number[] = []
      for (const cardId of genSelected) {
        try {
          const res = await generateGroupVariants('card' + cardId, { card_ids: [cardId], variants })
          if (res.success) okCards += 1; else { failCards += 1; failedIds.push(cardId) }
        } catch { failCards += 1; failedIds.push(cardId) }
        done += 1
        setGenProgress({ done, total, ok: okCards, fail: failCards })
      }
      if (failCards === 0) addToast({ type: 'success', message: `已为 ${okCards} 张卡券各生成 ${variants.length} 个变体素材（共 ${okCards * variants.length} 个）` })
      else addToast({ type: 'warning', message: `生成完成：成功 ${okCards} 张，失败 ${failCards} 张（#${failedIds.join(' #')}），可稍后单独重试` })
      if (okCards > 0) setGenModalOpen(false)
    } finally {
      setGenSaving(false)
      setGenProgress(null)
    }
  }

  // 打开编辑弹窗
  const openEditModal = (card: CardData) => {
    setEditingCardId(card.id ?? null)
    setFormInitialData(cardToFormData(card))
    setShowFormModal(true)
  }

  // 打开复制弹窗
  const openCopyModal = (card: CardData) => {
    setEditingCardId(null)
    setFormInitialData(cardToCopyFormData(card))
    setShowFormModal(true)
    addToast({ type: 'info', message: '已复制卡券配置，请填写新的卡券名称' })
  }

  // 关闭编辑/复制弹窗
  const closeFormModal = () => {
    setShowFormModal(false)
    setEditingCardId(null)
    setFormInitialData(emptyCardFormData)
  }

  // 全选/取消全选
  const handleSelectAll = () => {
    if (selectedIds.size === pagedCards.length) {
      setSelectedIds(new Set())
    } else {
      setSelectedIds(new Set(pagedCards.map(c => c.id!).filter(Boolean)))
    }
  }

  // 单选
  const handleSelect = (id: number) => {
    const newSet = new Set(selectedIds)
    if (newSet.has(id)) {
      newSet.delete(id)
    } else {
      newSet.add(id)
    }
    setSelectedIds(newSet)
  }

  if (loading && cards.length === 0) {
    return <PageLoading />
  }

  return (
    <div className="space-y-4">
      {/* 页头（与商品管理一致） */}
      <div className="page-header flex-between flex-wrap gap-4">
        <div>
          <h1 className="page-title">卡券管理</h1>
          <p className="page-description">管理所有卡券信息</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button onClick={handleBatchCheckLinks} disabled={batchChecking} className="btn-ios-secondary">
            {batchChecking ? '验活中...' : selectedIds.size > 0 ? `验活选中（${selectedIds.size}）` : '批量验活链接'}
          </button>
          {selectedIds.size > 0 && (
            <button onClick={() => setBatchDeleteConfirm(true)} className="btn-ios-danger">
              <Trash2 className="w-4 h-4" />
              删除选中 ({selectedIds.size})
            </button>
          )}
          {selectedIds.size === 1 && (
            <button
              onClick={() => {
                const card = cards.find(c => selectedIds.has(c.id!))
                if (card) { setRelationReadonly(false); setRelationCard(card) }
              }}
              className="btn-ios-secondary"
            >
              <Link className="w-4 h-4" />
              关联商品
            </button>
          )}
          <button onClick={openCreateModal} className="btn-ios-primary">
            <Plus className="w-4 h-4" />
            新建卡券
          </button>
          <button onClick={() => loadCards()} className="btn-ios-secondary">
            <RefreshCw className="w-4 h-4" />
            刷新
          </button>
        </div>
      </div>

      {/* 筛选区域（与商品管理一致） */}
      <div className="vben-card">
        <div className="vben-card-body">
          <div className="flex flex-wrap items-end gap-4">
            <div className="input-group">
              <label className="input-label">搜索卡券</label>
              <div className="relative">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
                <input
                  type="text"
                  value={searchDraft}
                  onChange={e => setSearchDraft(e.target.value)}
                  onKeyDown={e => { if (e.key === 'Enter') handleSearch() }}
                  placeholder="搜索卡券名称或描述..."
                  className="input-ios pl-9"
                />
              </div>
            </div>
            <div className="input-group">
              <label className="input-label">卡券类型</label>
              <select
                value={typeDraft}
                onChange={e => setTypeDraft(e.target.value)}
                className="input-ios"
              >
                <option value="">全部</option>
                <option value="text">文本卡券</option>
                <option value="api">API卡券</option>
                <option value="data">批量数据</option>
                <option value="image">图片卡券</option>
              </select>
            </div>
            <div className="flex items-end gap-2 ml-auto">
              <button onClick={openGenModal} className="btn-ios-secondary !text-purple-600 hover:!bg-purple-50">
                <Layers className="w-4 h-4" />
                生成多素材
              </button>
              <button onClick={handleSearch} className="btn-ios-primary">
                <Search className="w-4 h-4" />
                查询
              </button>
              {(searchDraft || typeDraft) && (
                <button onClick={handleResetFilter} className="btn-ios-secondary text-red-500">
                  重置筛选
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* 卡券列表（与商品管理表格一致） */}
      <div className="vben-card flex flex-col" style={{ height: 'calc(100vh - 320px)', minHeight: '400px' }}>
        <div className="vben-card-header flex-shrink-0">
          <h2 className="vben-card-title">
            <Ticket className="w-4 h-4" />
            卡券列表
          </h2>
          <span className="badge-primary">{total} 张卡券</span>
        </div>
        <div className="flex-1 overflow-auto">
          {loading ? (
            <div className="flex justify-center py-8">
              <RefreshCw className="w-6 h-6 animate-spin text-blue-500" />
            </div>
          ) : (
            <table className="table-ios table-fixed cards-table min-w-[880px]">
              <thead className="sticky top-0 bg-white dark:bg-slate-800 z-10">
                <tr>
                  <th className="w-[40px] whitespace-nowrap">
                    <button
                      onClick={handleSelectAll}
                      className="p-1 hover:bg-gray-100 rounded"
                      title={selectedIds.size === pagedCards.length ? '取消全选' : '全选'}
                    >
                      {selectedIds.size === pagedCards.length && pagedCards.length > 0 ? (
                        <CheckSquare className="w-4 h-4 text-blue-600 dark:text-blue-400" />
                      ) : (
                        <Square className="w-4 h-4 text-gray-400" />
                      )}
                    </button>
                  </th>
                  <th className="whitespace-nowrap w-[40px]">ID</th>
                  <th className="whitespace-nowrap">名称</th>
                  <th className="whitespace-nowrap w-[60px]">类型</th>
                  <th className="whitespace-nowrap">内容预览</th>
                  <th className="whitespace-nowrap w-[80px]">发货设置</th>
                  <th className="whitespace-nowrap w-[60px]">状态</th>
                  <th className="whitespace-nowrap w-[160px]">时间</th>
                  <th className="whitespace-nowrap w-[200px] sticky right-0 bg-slate-50 dark:bg-slate-800">操作</th>
                </tr>
              </thead>
              <tbody>
                {pagedCards.length === 0 ? (
                  <tr>
                    <td colSpan={9}>
                      <div className="empty-state py-8">
                        <Ticket className="empty-state-icon" />
                        <p className="text-gray-500">{searchText || typeFilter ? '没有匹配的卡券' : '暂无卡券数据'}</p>
                      </div>
                    </td>
                  </tr>
                ) : (
                  pagedCards.map(card => (
                    <tr key={card.id} className={selectedIds.has(card.id!) ? 'bg-blue-50' : ''}>
                      <td>
                        <button
                          onClick={() => card.id && handleSelect(card.id)}
                          className="p-1 hover:bg-gray-100 rounded"
                        >
                          {selectedIds.has(card.id!) ? (
                            <CheckSquare className="w-4 h-4 text-blue-600 dark:text-blue-400" />
                          ) : (
                            <Square className="w-4 h-4 text-gray-400" />
                          )}
                        </button>
                      </td>
                      <td className="text-xs text-gray-500 align-top whitespace-nowrap">{card.id}</td>
                      {/* 名称列：主名称 + 可选的规格/备注副标题 */}
                      <td className="align-top min-w-[200px] max-w-[280px]">
                        <div className="flex flex-col gap-0.5">
                          <span className="font-medium text-slate-900 dark:text-slate-100 break-words" title={card.name}>
                            {card.name}
                          </span>
                          {card.link_status === 'alive' && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-300 w-fit" title={card.last_check_at ? `最近验活：${card.last_check_at}` : '链接有效'}>
                              链接有效
                            </span>
                          )}
                          {(card.link_status === 'dead' || card.link_status === 'partial') && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300 w-fit" title={card.last_check_at ? `最近验活：${card.last_check_at}，请尽快更换链接` : '链接失效'}>
                              {card.link_status === 'dead' ? '链接失效' : '部分失效'}
                            </span>
                          )}
                          <span
                            className={
                              'text-[11px] truncate block ' +
                              (card.source_path
                                ? 'text-slate-500 dark:text-slate-400'
                                : 'text-amber-600 dark:text-amber-400')
                            }
                            title={card.source_path || '未登记网盘目录：老卡券/无源卡券，链接失效时无法按目录补链'}
                          >
                            网盘目录：{card.source_path || '未登记'}
                          </span>
                          {card.is_multi_spec && (card.spec_name || card.spec_value) && (
                            <span className="text-[11px] text-blue-600 dark:text-blue-400">
                              规格：{card.spec_name} = {card.spec_value}
                            </span>
                          )}
                          {card.description && (
                            <span
                              className="text-[11px] text-slate-500 dark:text-slate-400 truncate max-w-[260px]"
                              title={card.description}
                            >
                              备注：{card.description}
                            </span>
                          )}
                        </div>
                      </td>
                      {/* 类型徽章 */}
                      <td className="align-top whitespace-nowrap">
                        <span className={`${cardTypeBadge[card.type] || 'badge-gray'} text-xs`}>
                          {cardTypeLabels[card.type] || card.type}
                        </span>
                      </td>
                      {/* 内容预览 */}
                      <td className="align-top">
                        {card.type === 'image' ? (
                          card.image_url ? (
                            <button
                              onClick={() => {
                                setPreviewImageUrl(card.image_url || '')
                                setIsImagePreviewOpen(true)
                              }}
                              className="px-2 py-1 text-xs font-medium bg-purple-100 text-purple-700 hover:bg-purple-200 dark:bg-purple-900/30 dark:text-purple-400 rounded transition-colors inline-flex items-center gap-1"
                            >
                              <Image className="w-3 h-3" />
                              查看原图
                            </button>
                          ) : (
                            <span className="text-gray-400 text-sm">暂无图片</span>
                          )
                        ) : (
                          <code className="text-xs bg-gray-100 dark:bg-gray-800 px-2 py-1 rounded block line-clamp-2 break-all">
                            {card.type === 'text' && (card.text_content || '-')}
                            {card.type === 'data' && (card.data_content ? `剩余 ${card.data_content.split('\n').filter((line: string) => line.trim()).length} 条` : '-')}
                            {card.type === 'api' && (card.api_config?.url || '-')}
                            {!['text', 'data', 'api', 'image'].includes(card.type) && '-'}
                          </code>
                        )}
                      </td>
                      {/* 发货设置：发货次数 + 延时 */}
                      <td className="align-top text-xs whitespace-nowrap">
                        <div className="flex flex-col gap-0.5">
                          <span className="text-slate-700 dark:text-slate-300">
                            已发货 <span className="font-medium">{card.delivery_count || 0}</span> 次
                          </span>
                          <span className="text-slate-500 dark:text-slate-400">
                            延时 {card.delay_seconds || 0} 秒
                          </span>
                        </div>
                      </td>
                      {/* 状态 */}
                      <td className="align-top whitespace-nowrap">
                        {card.enabled ? (
                          <span className="badge-success text-xs">启用</span>
                        ) : (
                          <span className="badge-gray text-xs">禁用</span>
                        )}
                      </td>
                      {/* 时间：创建 + 更新（副标题） */}
                      <td className="align-top text-gray-500 text-[11px] whitespace-nowrap">
                        <div className="flex flex-col gap-0.5">
                          <span title="创建时间">
                            创建：{card.created_at ? new Date(card.created_at).toLocaleString('zh-CN') : '-'}
                          </span>
                          <span className="text-gray-400" title="更新时间">
                            更新：{card.updated_at ? new Date(card.updated_at).toLocaleString('zh-CN') : '-'}
                          </span>
                        </div>
                      </td>
                      <td className="sticky right-0 bg-white dark:bg-slate-900">
                        <div className="cards-actions">
                          <button
                            onClick={() => setDetailCard(card)}
                            className="table-action-btn hover:!bg-blue-50"
                            title="查看明细"
                          >
                            <Eye className="w-4 h-4 text-blue-500" />
                          </button>
                          <button
                            onClick={() => openEditModal(card)}
                            className="table-action-btn hover:!bg-blue-50"
                            title="编辑"
                          >
                            <Edit2 className="w-4 h-4 text-blue-500" />
                          </button>
                          <button
                            onClick={() => openCopyModal(card)}
                            className="table-action-btn hover:!bg-cyan-50"
                            title="复制"
                          >
                            <Copy className="w-4 h-4 text-cyan-500" />
                          </button>
                          <button
                            onClick={() => { setRelationReadonly(false); setRelationCard(card) }}
                            className="table-action-btn hover:!bg-green-50"
                            title="管理关联商品"
                          >
                            <Link className="w-4 h-4 text-green-500" />
                          </button>
                          <button
                            onClick={() => handleCheckLinks(card)}
                            className="table-action-btn hover:!bg-amber-50"
                            title="验活网盘链接（夸克/百度/UC/阿里云盘/115/123/天翼/迅雷）"
                          >
                            <RefreshCw className="w-4 h-4 text-amber-500" />
                          </button>
                          <button
                            onClick={() => handleToggleEnabled(card)}
                            className="table-action-btn hover:!bg-blue-50"
                            title={card.enabled ? '禁用' : '启用'}
                          >
                            {card.enabled ? (
                              <Power className="w-4 h-4 text-green-500" />
                            ) : (
                              <PowerOff className="w-4 h-4 text-gray-400" />
                            )}
                          </button>
                          <button
                            onClick={() => setDeleteConfirm({ open: true, card })}
                            className="table-action-btn hover:!bg-red-50"
                            title="删除"
                          >
                            <Trash2 className="w-4 h-4 text-red-500" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
        </div>

        {/* 分页控件（与商品管理一致） */}
        {total > 0 && (
          <div className="flex-shrink-0 flex flex-col sm:flex-row items-center justify-between px-4 py-3 border-t border-gray-200 dark:border-gray-700 gap-3">
            <div className="flex items-center gap-2 text-sm text-gray-500">
              <span>每页</span>
              <select
                value={pageSize}
                onChange={e => { const newSize = Number(e.target.value); setPageSize(newSize); setPage(1); loadCards(1, newSize) }}
                className="px-2 py-1 border border-gray-300 dark:border-gray-600 rounded-md bg-white dark:bg-gray-800 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <option value={10}>10</option>
                <option value={20}>20</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
              </select>
              <span>条，共 {total} 条</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-sm text-gray-500">
                第 {page} / {totalPages} 页
              </span>
              <button
                onClick={() => { const p = Math.max(1, page - 1); setPage(p); loadCards(p) }}
                disabled={page <= 1}
                className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-gray-700 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <ChevronLeft className="w-5 h-5" />
              </button>
              <button
                onClick={() => { const p = Math.min(totalPages, page + 1); setPage(p); loadCards(p) }}
                disabled={page >= totalPages}
                className="p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-gray-700 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <ChevronRight className="w-5 h-5" />
              </button>
            </div>
          </div>
        )}
      </div>

      {/* 关联商品弹窗 */}
      {relationCard && (
        <CardItemRelationModal
          cardId={relationCard.id!}
          cardName={relationCard.name}
          onClose={() => { setRelationCard(null); setRelationReadonly(false) }}
          onSaved={loadCards}
          readonly={relationReadonly}
        />
      )}

      {/* 查看明细弹窗 */}
      {detailCard && (
        <CardDetailModal card={detailCard} onClose={() => setDetailCard(null)} />
      )}

      {/* 生成多素材弹窗 */}
      {genModalOpen && (
        <div className="modal-overlay" onClick={() => { if (!genSaving) setGenModalOpen(false) }}>
          <div className="modal-content !max-w-4xl" onClick={e => e.stopPropagation()}>
            {/* 固定头部 */}
            <div className="flex items-center justify-between px-5 pt-4 pb-3 border-b border-slate-200 dark:border-slate-700 flex-shrink-0">
              <h2 className="modal-title">生成多素材（一卡多变体）</h2>
              <button className="text-slate-400 hover:text-slate-600 text-lg leading-none" onClick={() => { if (!genSaving) setGenModalOpen(false) }}>✕</button>
            </div>

            {/* 说明（完整显示） */}
            <p className="px-5 pt-3 text-xs leading-relaxed text-slate-500 dark:text-slate-400 flex-shrink-0">
              从选中卡券的文案里解析课程内容（名称/节数/链接），按所选模板自动渲染不同样式的商品图，生成带不同价格的变体素材编入同一组；批量发布里用「按组分发」，每个账号自动上架没发过的变体。
            </p>

            {/* 可滚动内容区 */}
            <div className="flex-1 min-h-0 overflow-hidden px-5 py-4 grid grid-cols-1 md:grid-cols-2 gap-4">
              {/* 左：卡券多选 */}
              <div className="flex flex-col min-h-0 border border-slate-200 dark:border-slate-700 rounded-xl overflow-hidden">
                <div className="px-3 py-2.5 bg-slate-50 dark:bg-slate-800 border-b border-slate-200 dark:border-slate-700 flex-shrink-0">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm font-semibold text-slate-700 dark:text-slate-200">选择卡券</span>
                    <button
                      className="text-xs text-blue-500 hover:underline disabled:opacity-40"
                      onClick={toggleGenAll}
                      disabled={genFilteredCards.length === 0}
                    >
                      {genAllPicked ? '取消全选' : '全选'}
                    </button>
                  </div>
                  <div className="relative">
                    <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-gray-400" />
                    <input
                      type="text"
                      className="input-ios !py-1.5 pl-8 text-sm"
                      placeholder="筛选卡券..."
                      value={genCardFilter}
                      onChange={e => setGenCardFilter(e.target.value)}
                    />
                  </div>
                </div>
                <div className="flex-1 overflow-y-auto">
                  {genFilteredCards.length === 0 && (
                    <p className="text-sm text-slate-400 text-center py-8">没有匹配的卡券</p>
                  )}
                  {genFilteredCards.map(c => (
                    <label
                      key={c.id}
                      className="flex items-start gap-2.5 px-3 py-2.5 border-b border-slate-100 dark:border-slate-800 last:border-0 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/60"
                    >
                      <input
                        type="checkbox"
                        className="accent-purple-500 mt-0.5"
                        checked={genSelected.has(c.id)}
                        onChange={() => toggleGenCard(c.id)}
                      />
                      <span className="flex-1 min-w-0">
                        <span className="block text-sm leading-snug text-slate-700 dark:text-slate-200 break-all">{c.name}</span>
                        {c.description && <span className="block text-xs text-slate-400 truncate mt-0.5">{c.description.slice(0, 42)}</span>}
                      </span>
                      <span className="text-xs text-slate-400 flex-none mt-0.5">#{c.id}</span>
                    </label>
                  ))}
                </div>
                <div className="px-3 py-2 bg-slate-50 dark:bg-slate-800 border-t border-slate-200 dark:border-slate-700 text-xs text-slate-500 flex-shrink-0">
                  已选 <b className="text-purple-600">{genSelected.size}</b> 张
                </div>
              </div>

              {/* 右：变体配置 */}
              <div className="flex flex-col min-h-0">
                <div className="flex items-center justify-between mb-2 flex-shrink-0">
                  <span className="text-sm font-semibold text-slate-700 dark:text-slate-200">变体列表</span>
                  <button
                    className="text-xs text-blue-500 hover:underline disabled:opacity-40"
                    onClick={() => setGenVariants([...genVariants, { template: 'f2', title_suffix: '', price: '', remark: '' }])}
                    disabled={genVariants.length >= 9}
                  >
                    + 添加变体
                  </button>
                </div>
                <div className="flex-1 min-h-0 overflow-y-auto space-y-3 pr-1">
                  {genVariants.map((v, i) => (
                    <div key={i} className="border border-slate-200 dark:border-slate-700 rounded-xl p-3 bg-slate-50/50 dark:bg-slate-800/40">
                      <div className="flex items-center justify-between mb-2">
                        <span className="text-xs font-semibold text-slate-500 dark:text-slate-400">变体 {i + 1}</span>
                        <button
                          className="text-xs text-slate-400 hover:text-red-500 disabled:opacity-40"
                          onClick={() => setGenVariants(genVariants.filter((_, j) => j !== i))}
                          disabled={genVariants.length <= 1}
                        >移除</button>
                      </div>
                      <label className="block mb-2">
                        <span className="text-xs text-slate-500 dark:text-slate-400">图片模板</span>
                        <select
                          className="input-ios !py-1.5 mt-1 w-full text-sm"
                          value={v.template}
                          onChange={e => setGenVariants(genVariants.map((x, j) => j === i ? { ...x, template: e.target.value } : x))}
                        >
                          {GEN_TEMPLATES.map(t => <option key={t.key} value={t.key}>{t.label}</option>)}
                        </select>
                      </label>
                      <label className="block mb-2">
                        <span className="text-xs text-slate-500 dark:text-slate-400">标题尾缀</span>
                        <input
                          className="input-ios !py-1.5 mt-1 w-full text-sm"
                          placeholder="如：限时特价（留空则不加）"
                          value={v.title_suffix}
                          onChange={e => setGenVariants(genVariants.map((x, j) => j === i ? { ...x, title_suffix: e.target.value } : x))}
                        />
                      </label>
                      <div className="grid grid-cols-2 gap-2">
                        <label className="block">
                          <span className="text-xs text-slate-500 dark:text-slate-400">价格</span>
                          <input
                            className="input-ios !py-1.5 mt-1 w-full text-sm"
                            placeholder="如 4.9"
                            type="number"
                            step="0.1"
                            value={v.price}
                            onChange={e => setGenVariants(genVariants.map((x, j) => j === i ? { ...x, price: e.target.value } : x))}
                          />
                        </label>
                        <label className="block">
                          <span className="text-xs text-slate-500 dark:text-slate-400">备注标记</span>
                          <input
                            className="input-ios !py-1.5 mt-1 w-full text-sm"
                            placeholder="如：F2红火"
                            value={v.remark}
                            onChange={e => setGenVariants(genVariants.map((x, j) => j === i ? { ...x, remark: e.target.value } : x))}
                          />
                        </label>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* 固定底部按钮条 */}
            <div className="flex items-center justify-end gap-2 px-5 py-3 border-t border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/60 flex-shrink-0 rounded-b-lg">
              {genProgress ? (
                <span className="mr-auto text-xs text-purple-600 font-medium">
                  生成中 {genProgress.done}/{genProgress.total} 张（成功 {genProgress.ok} · 失败 {genProgress.fail}）—— 每变体需渲染几十秒，请勿关闭
                </span>
              ) : (
                <span className="mr-auto text-xs text-slate-400">将为每张选中卡券生成 {genVariants.length} 个变体素材</span>
              )}
              <button className="btn-ios-secondary" disabled={genSaving} onClick={() => { if (!genSaving) setGenModalOpen(false) }}>取消</button>
              <button className="btn-ios-primary" disabled={genSaving || genSelected.size === 0} onClick={handleGenerate}>
                {genSaving ? '生成中...' : `为 ${genSelected.size} 张卡券生成变体`}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 编辑/复制弹窗 */}
      {showFormModal && (
        <CardFormModal
          cardId={editingCardId}
          initialData={formInitialData}
          onClose={closeFormModal}
          onSaved={loadCards}
        />
      )}

      {/* 图片预览弹窗 */}
      {isImagePreviewOpen && (
        <div className="modal-overlay">
          <div className="modal-content max-w-2xl">
            <div className="modal-header">
              <h2 className="modal-title">图片预览</h2>
              <button onClick={() => setIsImagePreviewOpen(false)} className="modal-close">&times;</button>
            </div>
            <div className="modal-body flex items-center justify-center">
              <img src={previewImageUrl} alt="卡券图片" className="max-w-full max-h-[60vh] object-contain rounded" />
            </div>
          </div>
        </div>
      )}

      {/* 删除确认弹窗 */}
      <ConfirmModal
        isOpen={deleteConfirm.open}
        title="删除卡券"
        message={`确定要删除卡券"${deleteConfirm.card?.name}"吗？此操作不可恢复。`}
        onConfirm={handleDelete}
        onCancel={() => setDeleteConfirm({ open: false, card: null })}
      />
      <ConfirmModal
        isOpen={batchDeleteConfirm}
        title="批量删除卡券"
        message={`确定要删除选中的 ${selectedIds.size} 张卡券吗？此操作不可恢复。`}
        onConfirm={handleBatchDelete}
        onCancel={() => setBatchDeleteConfirm(false)}
      />
    </div>
  )
}
