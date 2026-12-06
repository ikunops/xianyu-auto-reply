/**
 * 商品发布 API 接口层
 *
 * 功能：
 * 1. 素材库 CRUD
 * 2. 单品发布 / 批量发布
 * 3. 发布日志查询
 */
import { get, post, put, del } from '@/utils/request'
import type { ApiResponse } from '@/types'

const PREFIX = '/api/v1/product-publish'

// ==================== 类型定义 ====================

/** 素材的网盘来源：网盘目录 → 分享链接 → 卡券 这条链路的落点（正常一条素材只有一个来源） */
export interface MaterialSource {
  source_type: string
  source_path: string
  share_url: string
  extract_code: string
  link_status: string
  last_check_at: string | null
  is_primary: boolean
}

export interface ProductMaterial {
  id: number
  user_id: number
  username?: string  // 管理员场景返回
  title: string
  description: string
  price: number
  original_price?: number | null
  category?: string | null
  images: string[]
  delivery_method: 'express' | 'pickup'
  postage: number
  address?: string | null
  brand?: string | null
  condition: string
  remark?: string | null
  stock?: number | null
  spec_name?: string | null
  spec_value?: string | null
  created_at: string
  updated_at: string
  published_accounts?: string[]
  sources?: MaterialSource[]
  group_key?: string | null
}

export interface MaterialCreateParams {
  title: string
  description: string
  price: number
  original_price?: number | null
  category?: string
  images: string[]
  delivery_method?: 'express' | 'pickup'
  postage?: number
  address?: string
  brand?: string
  condition?: string
  remark?: string
  stock?: number
  spec_name?: string
  spec_value?: string
}

export interface MaterialListResponse {
  success: boolean
  message: string
  data: {
    list: ProductMaterial[]
    total: number
    page: number
    page_size: number
    total_pages: number
  }
}

export interface PublishLog {
  id: number
  user_id: number
  username?: string  // 管理员场景返回
  account_id: string
  title: string
  description?: string
  price?: string
  material_id?: number | null
  batch_id?: string | null
  status: 'pending' | 'publishing' | 'success' | 'failed'
  item_url?: string | null
  item_id?: string | null
  error_message?: string | null
  resolved_address_id?: number | null
  resolved_address_text?: string | null
  address_source?: 'material' | 'account_pool' | 'global_pool' | 'personal_pool' | null
  created_at: string
  updated_at: string
}

export interface PublishLogListResponse {
  success: boolean
  message: string
  data: {
    list: PublishLog[]
    total: number
    page: number
    page_size: number
    total_pages: number
  }
}

export interface BatchAccountStatus {
  account_id: string
  total: number
  success: number
  failed: number
  publishing: number
  pending: number
  sync_status: 'pending' | 'running' | 'success' | 'failed' | 'skipped' | 'unknown'
  sync_message: string
  sync_total_count: number
  sync_saved_count: number
}

export interface BatchStatusResponse {
  success: boolean
  message: string
  data: {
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
    failures?: BatchPublishFailure[]
  }
}

export interface BatchPublishFailure {
  account_id: string
  title: string
  error_message: string
  stage?: string
  stage_at?: string
  at?: string
}

export interface PublishSingleResponseData {
  item_url?: string | null
  item_id?: string | null
  log_id?: number
  sync_status?: 'success' | 'failed' | 'skipped'
  sync_message?: string | null
  sync_total_count?: number
  sync_saved_count?: number
}

export type PublishSingleResponse = ApiResponse<PublishSingleResponseData>

export interface PublishBatchResponseData {
  batch_id: string
  total: number
}

export type PublishBatchResponse = ApiResponse<PublishBatchResponseData>

// ==================== 素材库接口 ====================

/** 创建素材 */
export const createMaterial = (params: MaterialCreateParams): Promise<ApiResponse> =>
  post(`${PREFIX}/materials`, params)

/** 分页查询素材列表 */
export const getMaterials = (
  page = 1,
  pageSize = 20,
  filters?: { title?: string; category?: string; condition?: string }
): Promise<MaterialListResponse> => {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  })
  if (filters?.title) params.append('title', filters.title)
  if (filters?.category) params.append('category', filters.category)
  if (filters?.condition) params.append('condition', filters.condition)
  return get(`${PREFIX}/materials?${params}`)
}

/** 获取单条素材详情 */
export const getMaterial = (id: number): Promise<ApiResponse> =>
  get(`${PREFIX}/materials/${id}`)

/** 更新素材 */
export const updateMaterial = (
  id: number,
  params: Partial<MaterialCreateParams>
): Promise<ApiResponse> => put(`${PREFIX}/materials/${id}`, params)

/** 删除素材 */
export const deleteMaterial = (id: number): Promise<ApiResponse> =>
  del(`${PREFIX}/materials/${id}`)

/** 批量删除素材 */
export const batchDeleteMaterials = (ids: number[]): Promise<ApiResponse> =>
  post(`${PREFIX}/materials/batch-delete`, { ids })

// ==================== 发布接口 ====================

/** 单品发布（同步，超时时间需设长） */
export const publishSingle = (params: {
  account_id: string
  title: string
  description: string
  price: number
  original_price?: number | null
  category?: string
  /** 素材ID（从素材库导入时带上；带上才会在发布成功后自动绑定该素材的卡券） */
  material_id?: number
  images: string[]        // 本地绝对路径，由 uploadProductImages 返回
  address?: string
  delivery_method?: string
  postage?: number
  brand?: string
  condition?: string
}): Promise<PublishSingleResponse> =>
  post(`${PREFIX}/publish/single`, params, { timeout: 600000 }) // 10分钟超时

/** 批量发布（异步，立即返回 batch_id） */
export const publishBatch = (params: {
  account_ids: string[]
  material_ids: number[]
  batch_size?: number
  rest_seconds?: number
  item_interval_seconds?: number
  publish_mode?: 'matrix' | 'group'
  account_material_map?: Record<string, number[]>
}): Promise<PublishBatchResponse> => post(`${PREFIX}/publish/batch`, params)

/** 查询批量发布任务状态 */
export const getBatchStatus = (batchId: string): Promise<BatchStatusResponse> =>
  get(`${PREFIX}/publish/batch/${batchId}/status`)

/** 列出后端仍在进行的批次（换设备/清缓存也能看到） */
export const getActiveBatches = (): Promise<{
  success: boolean
  message: string
  data?: { batches: { batch_id: string; account_order: string[]; started_at?: number; material_count?: number }[] }
}> => get(`${PREFIX}/publish/batch/active`)

// ==================== 图片上传 ====================

/** 上传商品图片（返回本地路径供 Playwright 使用 + URL 供预览）
 *  注意：不要手动设置 Content-Type，axios 会自动添加正确的 multipart boundary
 */
export const uploadProductImages = async (files: File[]): Promise<{
  success: boolean
  message: string
  data?: { paths: string[]; urls: string[] }
}> => {
  const formData = new FormData()
  files.forEach(f => formData.append('files', f))
  return post(`${PREFIX}/upload/images`, formData)
}

/** 分页查询发布日志 */
export const getPublishLogs = (
  page = 1,
  pageSize = 20,
  accountId?: string,
  status?: string
): Promise<PublishLogListResponse> => {
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  })
  if (accountId) params.append('account_id', accountId)
  if (status) params.append('status', status)
  return get(`${PREFIX}/logs?${params}`)
}

export const clearPublishLogs = async (): Promise<{ success: boolean; message: string }> => {
  return del<{ success: boolean; message: string }>(`${PREFIX}/logs/clear`)
}

// ==================== 素材组（一卡多素材变体） ====================

export interface GroupPreviewVariant {
  id: number
  title: string
  price: number
  images: string[]
  remark: string | null
}
export interface GroupPreviewAccount {
  account_id: string
  account_name: string
}
export interface GroupPreviewData {
  group_key: string
  variants: GroupPreviewVariant[]
  accounts: GroupPreviewAccount[]
  matrix: Record<string, Record<string, { onsale: boolean; published: boolean }>>
  assignment: Record<string, { material_id: number; material_title: string }>
  shortage: number
}

/** 素材组分配预览：变体×账号的在售/发布状态 + 默认分配建议 */
export const previewGroupAssign = (groupKey: string): Promise<{ success: boolean; message: string; data?: GroupPreviewData }> =>
  get(`${PREFIX}/materials/group/${groupKey}/preview`)

/** 从基准素材生成组变体（复制内容套用尾缀/价格，编入组） */
export const generateGroupVariants = (
  groupKey: string,
  params: {
    card_ids: number[]
    variants: { template: string; title_suffix?: string; price?: number; remark?: string }[]
  }
): Promise<{ success: boolean; message: string; data?: { created: { id: number; title: string; price: number; image?: string; template?: string }[]; group_key: string } }> =>
  post(`${PREFIX}/materials/group/${groupKey}/generate`, params)

/** 批量发布请求的组模式字段（publish_mode + account_material_map） */
export interface GroupPublishParams {
  publish_mode?: 'matrix' | 'group'
  account_material_map?: Record<string, number[]>
}
