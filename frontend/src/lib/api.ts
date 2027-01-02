import { getClientId } from './clientId';
import {
  DashboardStats,
  DocumentItem,
  SourceCatalog,
  Slide,
  HistoricalQuestion,
  Quiz,
  GeneratedQuestion,
  IngestionStatus,
  UploadDuplicateReport,
  TopicItem,
  TopicSummary,
  TagItem,
  TagPreviewResponse,
  SharePointSyncStatus,
  SharePointFileItem,
  IngestionJobItem,
  SharePointSyncResponse,
  SpConfig, SpDrive, SpBrowse, SpSelection, SpPlan, SpStage, SpTransfer, SpImportStatus,
  SpNotImportedResponse, SpIndexStepResponse, SpIndexState, SpHideFolderResponse,
  SpAdminVerifyResponse, SpAdminFolder, SpAdminBrowse, SpAdminSearchResult,
  CustomPptTemplate,
  RequeueResponse,
  JobActionResponse,
  JobRetryResponse,
  QuestionDetail,
  TopicPath,
  RepeatEntry,
  EditHistoryItem,
  TaxonomyV6,
  DeckMeta,
  BatchRegisterPayload,
  BatchRegisterResponse,
  BatchStatusResponse,
  ActiveBatchResponse,
  CancelPendingResponse,
  AnomalySummary,
  NeedsReviewCounts,
  HeldDeckItem,
  HeldDeckDetail,
  HeldDeckRerunResponse,
  HeldDeckSalvageResponse,
  HeldDeckDeleteResponse,
  HeldDeckAdmitResponse,
  CostsSimpleResponse,
  CostsSummaryResponse,
  DocumentsCostResponse,
  CostRefreshStatusResponse,
} from './types';

// Module-scoped fetch shadow, applied to every existing fetch() call site in this file with no
// per-call changes needed. Does two things:
//  1. Attaches X-API-Key automatically once NEXT_PUBLIC_API_KEY is set (matches the optional
//     backend auth gate -- see API_KEY_SECRET in config.py). A no-op while that env var is unset.
//  2. Retries GET requests up to 2 extra times with exponential backoff (300ms, 900ms) on a
//     network failure or a 429/5xx response. Only GET is retried -- retrying a POST/PUT/DELETE
//     here could duplicate a write (e.g. double-create), so those still fail on the first error
//     and are handled by their own call sites (chunked upload already has its own retry loop).
const INTERACTIVE_URL_RE = /\/(quizzes\/generate|quizzes\/export|prompt-quiz\/|quizzes\/[^/?]+\/export|quizzes\/questions\/[^/?]+\/action)/;
const INTERACTIVE_TIMEOUT_MS = 120_000;
const RETRYABLE_STATUSES = new Set([429, 502, 503, 504]);
const RETRY_DELAYS_MS = [300, 900];

const fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
  const finalInit: RequestInit = {
    ...init,
    credentials: init.credentials || 'include',
  };

  const method = (finalInit.method || 'GET').toUpperCase();
  if (method !== 'GET') {
    // Interactive AI/export calls must never hang the UI forever. Long file transfers (uploads,
    // SharePoint imports) are deliberately NOT capped here.
    const urlText = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (!finalInit.signal && INTERACTIVE_URL_RE.test(urlText)) {
      finalInit.signal = AbortSignal.timeout(INTERACTIVE_TIMEOUT_MS);
    }
    try {
      const response = await globalThis.fetch(input, finalInit);
      if (response.status === 401 && typeof window !== 'undefined') {
        const isAuthLogin = urlText.includes('/auth/login');
        const authGuardEnabled = process.env.NEXT_PUBLIC_AUTH_GUARD === '1' || process.env.NEXT_PUBLIC_AUTH_GUARD === 'true';
        if (!isAuthLogin && authGuardEnabled) {
          const currentPath = window.location.pathname;
          if (currentPath !== '/login' && currentPath !== '/pending') {
            // eslint-disable-next-line @next/next/no-location-assign-relative-destination
            window.location.href = `/login?redirect=${encodeURIComponent(currentPath)}`;
          }
        }
      }
      return response;
    } catch (err) {
      if (err && typeof err === 'object' && (err as { name?: string }).name === 'TimeoutError') {
        throw new Error('This is taking longer than expected. Please try again in a moment.');
      }
      throw err;
    }
  }

  let lastError: unknown;
  for (let attempt = 0; attempt <= RETRY_DELAYS_MS.length; attempt++) {
    try {
      const response = await globalThis.fetch(input, finalInit);
      if (response.status === 401 && typeof window !== 'undefined') {
        const urlText = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        const isAuthLogin = urlText.includes('/auth/login');
        const authGuardEnabled = process.env.NEXT_PUBLIC_AUTH_GUARD === '1' || process.env.NEXT_PUBLIC_AUTH_GUARD === 'true';
        if (!isAuthLogin && authGuardEnabled) {
          const currentPath = window.location.pathname;
          if (currentPath !== '/login' && currentPath !== '/pending') {
            // eslint-disable-next-line @next/next/no-location-assign-relative-destination
            window.location.href = `/login?redirect=${encodeURIComponent(currentPath)}`;
          }
        }
      }
      if (!RETRYABLE_STATUSES.has(response.status) || attempt === RETRY_DELAYS_MS.length) {
        return response;
      }
      lastError = new Error(`HTTP ${response.status}`);
    } catch (err) {
      // An intentional abort (e.g. a stale search superseded by a newer filter change) is not a
      // transient failure -- retrying it would just refire a request the caller already gave up
      // on, racing the request that replaced it.
      if (err && typeof err === 'object' && (err as { name?: string }).name === 'AbortError') {
        throw err;
      }
      lastError = err;
      if (attempt === RETRY_DELAYS_MS.length) {
        throw err;
      }
    }
    await new Promise((resolve) => setTimeout(resolve, RETRY_DELAYS_MS[attempt]));
  }
  throw lastError;
};

function isDeployedBrowserHost(): boolean {
  if (typeof window === 'undefined') return false;
  const host = window.location.hostname;
  return Boolean(host) && host !== 'localhost' && host !== '127.0.0.1';
}

export function getApiBase(): string {
  // In the browser on any deployed host (Vercel *.vercel.app or custom domain like library.qshala.com),
  // always use same-origin /api/v1 via Next.js rewrites so session cookies and CORS work cleanly.
  if (isDeployedBrowserHost()) {
    return '/api/v1';
  }
  if (process.env.NEXT_PUBLIC_API_URL) {
    return process.env.NEXT_PUBLIC_API_URL;
  }
  if (typeof window !== 'undefined') {
    return '/api/v1';
  }
  if (process.env.VERCEL_URL) {
    return `https://${process.env.VERCEL_URL}/api/v1`;
  }
  return 'http://localhost:8000/api/v1';
}

export function resolveMediaUrl(url: string | null | undefined): string {
  if (!url) return '';
  if (url.startsWith('http://') || url.startsWith('https://') || url.startsWith('data:') || url.startsWith('blob:')) {
    return url;
  }
  const cleanPath = url.startsWith('/') ? url : `/${url}`;
  
  // Return static edge path directly so Next.js Edge CDN serves assets with 0ms cold start
  return cleanPath;
}

export function getFallbackMediaUrl(currentUrl: string): string | null {
  if (!currentUrl) return null;
  // Layer 1 -> Layer 2: If Edge CDN (/static/...) fails, fallback to backend API service /api/v1/static/...
  if (currentUrl.startsWith('/static/')) {
    return `/api/v1${currentUrl}`;
  }
  // Layer 2 -> Layer 3: If backend API (/api/v1/static/...) fails, fallback to internal Next.js media streamer /api/media/...
  if (currentUrl.startsWith('/api/v1/static/')) {
    const rel = currentUrl.replace('/api/v1/static/', '');
    return `/api/media/${rel.replace(/^\/+/, '')}`;
  }
  if (currentUrl.includes('/static/') && !currentUrl.includes('/api/v1/static/') && !currentUrl.includes('/api/media/')) {
    return currentUrl.replace('/static/', '/api/v1/static/');
  }
  return null;
}

// Vercel rejects any request body over ~4.5 MB with a 413 before it ever reaches the backend.
// On deployed browser hosts (including library.qshala.com and *.vercel.app), session auth uses a
// same-origin HttpOnly cookie, so uploads must still travel through /api/v1 with <= 3.5 MB chunks
// rather than cross-origin to Cloud Run (which has no cookie and fails with 401).
export function shouldUseDirectUpload(): boolean {
  if (isDeployedBrowserHost()) return false;
  return Boolean((process.env.NEXT_PUBLIC_UPLOAD_API_URL || '').trim());
}

export function getUploadApiBase(): string {
  if (isDeployedBrowserHost()) {
    return '/api/v1';
  }
  const raw = (process.env.NEXT_PUBLIC_UPLOAD_API_URL || '').trim();
  if (!raw) return getApiBase();
  // The setting is easy to give as just the service address (https://<service>.run.app): every upload request then
  // 404s because the API lives under /api/v1. Add that part when it is missing.
  return withApiPath(raw);
}

/** `https://host` -> `https://host/api/v1`; an address that already ends in /api or /api/v1 is left as it is. */
export function withApiPath(base: string): string {
  const clean = base.replace(/\/+$/, '');
  return /\/api(\/v\d+)?$/.test(clean) ? clean : `${clean}/api/v1`;
}

// Size of each slice sent by uploadDocumentChunked. Exported so the UI can show the same number.
// 24 MB: Cloud Run enforces a hard 32 MiB request-body cap on HTTP/1 (no limit only if the service
// speaks HTTP/2 end-to-end, which the backend doesn't). A 50 MB slice was fine on Render -- which
// has no such cap -- but silently gets dropped mid-request on Cloud Run, which looks like the
// upload resetting rather than a clean error. 24 MB leaves comfortable headroom under the 32 MiB
// ceiling (multipart overhead, any proxy in front, etc) while keeping the chunk count lower than
// a more conservative 16 MB would. The real cost of a smaller slice is only that a failed slice
// has to resend less.
export const UPLOAD_CHUNK_SIZE = 24 * 1024 * 1024;
// Vercel Serverless Functions enforce a hard 4.5 MB request body limit.
// When uploads travel through Vercel rewrites (non-localhost without direct Cloud Run proxy bypass),
// slice uploads into <= 3.5 MB requests so every chunk clears the platform gateway safely.
export const VERCEL_SAFE_CHUNK_SIZE = Math.floor(3.5 * 1024 * 1024);
// How many slices of one file are sent at the same time (after the first, which creates the upload on the server). One
// slice at a time leaves the connection idle between requests and, on a long-distance link, far below its speed.
// Set NEXT_PUBLIC_UPLOAD_PARALLEL=1 to go back to one at a time. Kept small: every slice in flight holds a server
// connection, and the server stores slices one after another per upload anyway.
export const UPLOAD_PARALLEL_SLICES = (() => {
  const n = Number.parseInt(process.env.NEXT_PUBLIC_UPLOAD_PARALLEL ?? '3', 10);
  return Number.isFinite(n) ? Math.min(6, Math.max(1, n)) : 3;
})();

/** Live numbers the Upload Center shows while a file is going up. */
export interface UploadProgressInfo {
  bytesSent: number;
  totalBytes: number;
  chunkIndex: number; // 1-based slice currently in flight
  totalChunks: number;
  chunkSize: number;
}

function makeAbortError(): Error {
  const e = new Error('Upload cancelled');
  e.name = 'AbortError';
  return e;
}

export function isAbortError(e: unknown): boolean {
  return !!e && typeof e === 'object' && (e as { name?: string }).name === 'AbortError';
}

// fetch() cannot report upload progress, XMLHttpRequest can. Resolves with a fetch-style
// Response so callers keep using handleResponse(). Aborting the signal really closes the
// connection (xhr.abort()), it does not just stop listening.
function xhrPost(
  url: string,
  body: FormData,
  opts?: { signal?: AbortSignal; onUploadProgress?: (loaded: number) => void }
): Promise<Response> {
  return new Promise((resolve, reject) => {
    if (opts?.signal?.aborted) {
      reject(makeAbortError());
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    xhr.withCredentials = true;
    xhr.responseType = 'text';

    const onAbort = () => xhr.abort();
    opts?.signal?.addEventListener('abort', onAbort, { once: true });
    const cleanup = () => opts?.signal?.removeEventListener('abort', onAbort);

    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts?.onUploadProgress?.(e.loaded);
    };
    xhr.onload = () => {
      cleanup();
      resolve(new Response(xhr.responseText, { status: xhr.status, statusText: xhr.statusText }));
    };
    xhr.onerror = () => {
      cleanup();
      reject(new Error('Network error during upload'));
    };
    xhr.onabort = () => {
      cleanup();
      reject(makeAbortError());
    };
    xhr.send(body);
  });
}

async function handleResponse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const errorText = await res.text();
    try {
      const errJson = JSON.parse(errorText);
      const detailMsg =
        typeof errJson.detail === 'object' && errJson.detail?.detail
          ? String(errJson.detail.detail)
          : typeof errJson.detail === 'string'
          ? errJson.detail
          : Array.isArray(errJson.detail)
          ? 'Some of the details you entered are not valid. Please check and try again.'
          : errJson.message || 'API request failed';
      const code = (typeof errJson.detail === 'object' && errJson.detail?.code) || errJson.code;
      const err = Object.assign(new Error(detailMsg), {
        code: typeof code === 'string' ? code : undefined,
        status: res.status,
      });
      throw err;
    } catch (e) {
      if (e instanceof Error && 'status' in e) throw e;
      throw new Error(errorText || `HTTP ${res.status}: ${res.statusText}`);
    }
  }
  if (res.status === 204) return undefined as T;
  try {
    return (await res.json()) as T;
  } catch (e) {
    // A request cancelled while its body is still arriving is not a bad response: let the AbortError through so
    // callers can ignore it (rapid filter changes cancel the older search).
    if (isAbortError(e)) throw e;
    throw new Error('The server sent an unexpected response. Please try again.');
  }
}

export interface QuestionSearchParams {
    query?: string;
    topic?: string;
    subtopic?: string;
    tag?: string;
    grade_min?: number;
    grade_max?: number;
    difficulty?: string;
    document_id?: string;
    document_ids?: string[];
    document_title?: string;
    duplicate_status?: string;
    question_format?: string;
    format?: string;
    slot?: string;
    play_mode?: string;
    round_type?: string;
    match?: 'exact' | 'smart';
    held?: 'exclude';
    sort_by?: string;
    sort_order?: 'asc' | 'desc';
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  }

function buildQuestionSearchQuery(params: QuestionSearchParams): string {
  const searchParams = new URLSearchParams();
  if (params.query) searchParams.append('query', params.query);
  if (params.topic) searchParams.append('topic', params.topic);
  if (params.subtopic) searchParams.append('subtopic', params.subtopic);
  if (params.tag) searchParams.append('tag', params.tag);
  if (params.grade_min) searchParams.append('grade_min', params.grade_min.toString());
  if (params.grade_max) searchParams.append('grade_max', params.grade_max.toString());
  if (params.difficulty) searchParams.append('difficulty', params.difficulty);
  if (params.document_id) searchParams.append('document_id', params.document_id);
  if (params.document_ids && params.document_ids.length > 0) {
    searchParams.append('document_ids', params.document_ids.join(','));
  }
  if (params.document_title) searchParams.append('document_title', params.document_title);
  if (params.duplicate_status) searchParams.append('duplicate_status', params.duplicate_status);
  if (params.question_format || params.format) searchParams.append('question_format', (params.question_format || params.format)!);
  if (params.slot) searchParams.append('slot', params.slot);
  if (params.round_type) searchParams.append('round_type', params.round_type);
  if (params.play_mode) searchParams.append('play_mode', params.play_mode);
  if (params.match === 'smart') searchParams.append('match', 'smart');
  if (params.held) searchParams.append('held', params.held);
  if (params.sort_by) searchParams.append('sort_by', params.sort_by);
  if (params.sort_order) searchParams.append('sort_order', params.sort_order);
  if (params.limit) searchParams.append('limit', params.limit.toString());
  if (params.offset) searchParams.append('offset', params.offset.toString());
  return searchParams.toString();
}

// SharePoint importer calls: surface the API's own message (e.g. "ask an admin to grant the app access") instead of raw JSON.
async function spJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${getApiBase()}/sharepoint${path}`, { cache: 'no-store', credentials: 'include', ...init });
  if (!res.ok) {
    let msg = `SharePoint request failed (HTTP ${res.status})`;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') msg = body.detail;
    } catch { /* keep the generic message */ }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}
const spPost = <T,>(path: string, body: unknown) =>
  spJson<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
const spDelete = <T,>(path: string) =>
  spJson<T>(path, { method: 'DELETE' });

export const api = {
  // SharePoint selective importer
  spConfig: () => spJson<SpConfig>('/config'),
  spDrives: () => spJson<{ drives: SpDrive[] }>('/drives'),
  spBrowse: (driveId: string, folderId?: string | null, nextUrl?: string | null) => {
    const q = new URLSearchParams({ drive_id: driveId });
    if (folderId) q.set('folder_id', folderId);
    if (nextUrl) q.set('next_url', nextUrl);
    return spJson<SpBrowse>(`/browse?${q.toString()}`);
  },
  spPlan: (sel: SpSelection) => spPost<SpPlan>('/plan', sel),
  spImport: (sel: SpSelection) => spPost<SpStage>('/import', sel),
  spTransferNext: (batchId?: string, limit = 3) => spPost<SpTransfer>(`/transfer-next?limit=${limit}${batchId ? `&batch_id=${encodeURIComponent(batchId)}` : ''}`, {}),
  spImportStatus: (batchId?: string) => spJson<SpImportStatus>(batchId ? `/import-status?batch_id=${encodeURIComponent(batchId)}` : '/import-status'),
  spIndexStep: (driveId?: string, budgetSeconds = 20) => {
    const q = new URLSearchParams();
    if (driveId) q.set('drive_id', driveId);
    if (budgetSeconds) q.set('budget_seconds', String(budgetSeconds));
    const qs = q.toString();
    return spPost<SpIndexStepResponse>(`/index/step${qs ? `?${qs}` : ''}`, {});
  },
  spIndexStatus: (driveId?: string) => {
    const q = new URLSearchParams();
    if (driveId) q.set('drive_id', driveId);
    const qs = q.toString();
    return spJson<SpIndexState>(`/index/status${qs ? `?${qs}` : ''}`);
  },
  spNotImported: (params?: {
    driveId?: string;
    limit?: number;
    offset?: number;
    view?: 'likely' | 'other' | 'all';
    includePdf?: boolean;
    folder?: string;
    q?: string;
    modified?: '30d' | '90d' | '1y' | 'older' | 'all';
  } | string, limit = 200, offset = 0) => {
    let driveId: string | undefined;
    let l = limit;
    let o = offset;
    let view: string | undefined;
    let includePdf: boolean | undefined;
    let folder: string | undefined;
    let qStr: string | undefined;
    let modified: string | undefined;

    if (typeof params === 'object' && params !== null) {
      driveId = params.driveId;
      if (params.limit !== undefined) l = params.limit;
      if (params.offset !== undefined) o = params.offset;
      view = params.view;
      includePdf = params.includePdf;
      folder = params.folder;
      qStr = params.q;
      modified = params.modified;
    } else {
      driveId = params;
    }

    const q = new URLSearchParams();
    if (driveId) q.set('drive_id', driveId);
    if (l) q.set('limit', String(l));
    if (o) q.set('offset', String(o));
    if (view) q.set('view', view);
    if (includePdf) q.set('include_pdf', '1');
    if (folder) q.set('folder', folder);
    if (qStr) q.set('q', qStr);
    if (modified) q.set('modified', modified);
    const qs = q.toString();
    return spJson<SpNotImportedResponse>(`/not-imported${qs ? `?${qs}` : ''}`);
  },
  spHideFolder: (folderId: string, driveId?: string, path?: string) =>
    spPost<SpHideFolderResponse>('/not-imported/hide-folder', { folder_id: folderId, drive_id: driveId, path }),
  spUnhideFolder: (folderId: string) =>
    spDelete<SpHideFolderResponse>(`/not-imported/hide-folder/${encodeURIComponent(folderId)}`),

  // SharePoint Admin Access Control
  spAdminVerify: (password: string) =>
    spPost<SpAdminVerifyResponse>('/admin/verify', { password }),

  spAdminBrowse: (token: string, driveId: string, folderId?: string | null, nextUrl?: string | null) => {
    const q = new URLSearchParams({ drive_id: driveId });
    if (folderId) q.set('folder_id', folderId);
    if (nextUrl) q.set('next_url', nextUrl);
    return spJson<SpAdminBrowse>(`/admin/browse?${q.toString()}`, {
      headers: { 'x-admin-token': token },
    });
  },

  spAdminGetAllowedFolders: (token: string, driveId?: string) => {
    const q = driveId ? `?drive_id=${encodeURIComponent(driveId)}` : '';
    return spJson<{ folders: SpAdminFolder[] }>(`/admin/allowed-folders${q}`, {
      headers: { 'x-admin-token': token },
    });
  },

  spAdminSaveAllowedFolder: (
    token: string,
    data: {
      drive_id: string;
      folder_id: string;
      folder_name?: string;
      folder_path?: string;
      display_name?: string;
      is_active?: boolean;
    }
  ) =>
    spJson<{ success: boolean; folder: SpAdminFolder }>('/admin/allowed-folders', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-admin-token': token,
      },
      body: JSON.stringify(data),
    }),

  spAdminDeleteAllowedFolder: (token: string, folderId: string, driveId: string) =>
    spJson<{ success: boolean; message: string }>(
      `/admin/allowed-folders/${encodeURIComponent(folderId)}?drive_id=${encodeURIComponent(driveId)}`,
      {
        method: 'DELETE',
        headers: { 'x-admin-token': token },
      }
    ),

  spAdminSearch: (token: string, driveId: string, query: string, folderId?: string | null) => {
    const q = new URLSearchParams({ drive_id: driveId, q: query });
    if (folderId) q.set('folder_id', folderId);
    return spJson<SpAdminSearchResult>(`/admin/search?${q.toString()}`, {
      headers: { 'x-admin-token': token },
    });
  },

  // ---- Custom PPT Templates ----
  listTemplates: async (category?: string): Promise<CustomPptTemplate[]> => {
    const url = category ? `${getApiBase()}/templates?category=${encodeURIComponent(category)}` : `${getApiBase()}/templates`;
    const res = await fetch(url);
    return handleResponse<CustomPptTemplate[]>(res);
  },

  getTemplate: async (id: string): Promise<CustomPptTemplate> => {
    const res = await fetch(`${getApiBase()}/templates/${id}`);
    return handleResponse<CustomPptTemplate>(res);
  },

  extractTemplateChunked: async (
    file: File,
    name: string,
    category: 'qshala_school' | 'zvq',
    description?: string,
    onProgress?: (pct: number, currentChunk: number, totalChunks: number) => void
  ): Promise<CustomPptTemplate> => {
    // 12 MB chunks locally for fast streaming, or 3.5 MB through same-origin Vercel rewrites
    const useVercelProxyChunks = isDeployedBrowserHost() && !shouldUseDirectUpload();
    const chunkSize = useVercelProxyChunks ? VERCEL_SAFE_CHUNK_SIZE : 12 * 1024 * 1024;
    const totalChunks = Math.max(1, Math.ceil(file.size / chunkSize));
    const uploadId = `tpl_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
    const uploadApiBase = getUploadApiBase();

    let lastResult: CustomPptTemplate | null = null;

    for (let i = 0; i < totalChunks; i++) {
      const start = i * chunkSize;
      const end = Math.min(start + chunkSize, file.size);
      const slice = file.slice(start, end);

      const chunkForm = new FormData();
      chunkForm.append('chunk', slice, file.name);
      chunkForm.append('upload_id', uploadId);
      chunkForm.append('chunk_index', i.toString());
      chunkForm.append('total_chunks', totalChunks.toString());
      chunkForm.append('name', name);
      chunkForm.append('category', category);
      if (description) {
        chunkForm.append('description', description);
      }
      chunkForm.append('filename', file.name);

      const res = await fetch(`${uploadApiBase}/templates/extract-chunk`, {
        method: 'POST',
        body: chunkForm,
      });

      if (!res.ok) {
        const text = await res.text();
        let errMsg = `Upload failed with status ${res.status}`;
        try {
          const j = JSON.parse(text);
          errMsg = j.detail || j.message || errMsg;
        } catch {
          if (text.includes('413') || text.includes('Too Large')) {
            errMsg = 'Request payload too large for network gateway. Slicing failed.';
          } else if (text.length > 0 && text.length < 200) {
            errMsg = text;
          }
        }
        throw new Error(errMsg);
      }

      const json = await res.json();
      if (onProgress) {
        const pct = Math.round(((i + 1) / totalChunks) * 100);
        onProgress(pct, i + 1, totalChunks);
      }

      if (json.status === 'COMPLETED' && json.template) {
        lastResult = json.template as CustomPptTemplate;
      }
    }

    if (!lastResult) {
      throw new Error('Template extraction completed without returning template profile');
    }
    return lastResult;
  },

  extractTemplate: async (
    formData: FormData,
    onProgress?: (pct: number, currentChunk: number, totalChunks: number) => void
  ): Promise<CustomPptTemplate> => {
    const file = formData.get('file');
    const name = (formData.get('name') as string) || '';
    const category = ((formData.get('category') as string) || 'qshala_school') as 'qshala_school' | 'zvq';
    const description = (formData.get('description') as string) || undefined;

    // If file is present and larger than 3.5 MB, automatically use chunked streaming
    if (file instanceof File && file.size > 3.5 * 1024 * 1024) {
      return api.extractTemplateChunked(file, name, category, description, onProgress);
    }

    // Small files (<= 3.5 MB) fit through the same-origin proxy, which carries the login cookie
    const res = await fetch(`${getApiBase()}/templates/extract`, {
      method: 'POST',
      body: formData,
    });
    return handleResponse<CustomPptTemplate>(res);
  },

  deleteTemplate: async (id: string): Promise<{ message: string; id: string }> => {
    const res = await fetch(`${getApiBase()}/templates/${id}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string; id: string }>(res);
  },

  getTemplatePreviewUrl: (id: string, slide?: string): string => {
    return slide ? `${getApiBase()}/templates/${id}/preview?slide=${encodeURIComponent(slide)}` : `${getApiBase()}/templates/${id}/preview`;
  },

  getTemplateDownloadUrl: (id: string): string => {
    return `${getApiBase()}/templates/${id}/download`;
  },


  // Stats
  getStats: async (): Promise<DashboardStats> => {
    const res = await fetch(`${getApiBase()}/stats`, { cache: 'no-store' });
    return handleResponse<DashboardStats>(res);
  },

  // Operating Costs & Ledger
  getCostsSimple: async (period?: string): Promise<CostsSimpleResponse> => {
    const q = period ? `?period=${encodeURIComponent(period)}` : '';
    const res = await fetch(`${getApiBase()}/costs/simple${q}`, { cache: 'no-store', credentials: 'include' });
    return handleResponse<CostsSimpleResponse>(res);
  },

  getCostsSummary: async (period?: string): Promise<CostsSummaryResponse> => {
    const q = period ? `?period=${encodeURIComponent(period)}` : '';
    const res = await fetch(`${getApiBase()}/costs/summary${q}`, { cache: 'no-store', credentials: 'include' });
    return handleResponse<CostsSummaryResponse>(res);
  },

  getCostsDocuments: async (limit = 20, offset = 0): Promise<DocumentsCostResponse> => {
    const res = await fetch(`${getApiBase()}/costs/documents?limit=${limit}&offset=${offset}`, { cache: 'no-store', credentials: 'include' });
    return handleResponse<DocumentsCostResponse>(res);
  },

  getCostsRefreshStatus: async (): Promise<CostRefreshStatusResponse> => {
    const res = await fetch(`${getApiBase()}/costs/refresh-status`, { cache: 'no-store', credentials: 'include' });
    if (res.status === 404) {
      const fallback = await fetch(`${getApiBase()}/costs/refresh/status`, { cache: 'no-store', credentials: 'include' });
      return handleResponse<CostRefreshStatusResponse>(fallback);
    }
    return handleResponse<CostRefreshStatusResponse>(res);
  },

  // Documents
  listDocuments: async (): Promise<DocumentItem[]> => {
    const res = await fetch(`${getApiBase()}/documents?limit=200`, { cache: 'no-store' });
    return handleResponse<DocumentItem[]>(res);
  },

  getDocumentSources: async (): Promise<SourceCatalog> => {
    const res = await fetch(`${getApiBase()}/documents/sources`, { cache: 'no-store' });
    return handleResponse<SourceCatalog>(res);
  },

  getDocument: async (id: string): Promise<DocumentItem> => {
    const res = await fetch(`${getApiBase()}/documents/${id}`, { cache: 'no-store' });
    return handleResponse<DocumentItem>(res);
  },

  getDocumentSlides: async (id: string): Promise<Slide[]> => {
    const res = await fetch(`${getApiBase()}/documents/${id}/slides`, { cache: 'no-store' });
    return handleResponse<Slide[]>(res);
  },

  getIngestionStatus: async (id: string): Promise<IngestionStatus> => {
    const res = await fetch(`${getApiBase()}/documents/${id}/status`, { cache: 'no-store' });
    return handleResponse<IngestionStatus>(res);
  },

  // Reopens the duplicate/reconciliation report from a past upload (see "View upload report" in
  // Recent uploads). null for a deck that predates this feature or never ran dedup (the backend
  // answers {} in that case; there's nothing useful to show, so this flattens to null here).
  getUploadReport: async (id: string): Promise<UploadDuplicateReport | null> => {
    const res = await fetch(`${getApiBase()}/documents/${id}/upload-report`, { cache: 'no-store' });
    const body = await handleResponse<Record<string, unknown>>(res);
    return 'reconciliation' in body ? (body as unknown as UploadDuplicateReport) : null;
  },

  uploadDocument: async (
    file: File,
    title?: string,
    year?: number,
    options?: {
      signal?: AbortSignal;
      onProgress?: (info: UploadProgressInfo) => void;
      batchId?: string;
      clientItemId?: string;
    }
  ): Promise<DocumentItem> => {
    const formData = new FormData();
    formData.append('file', file);
    if (title) formData.append('title', title);
    if (year) formData.append('year', year.toString());
    if (options?.batchId) formData.append('batch_id', options.batchId);
    if (options?.clientItemId) formData.append('client_item_id', options.clientItemId);

    const res = await xhrPost(`${getUploadApiBase()}/documents/upload`, formData, {
      signal: options?.signal,
      onUploadProgress: (loaded) =>
        options?.onProgress?.({
          bytesSent: Math.min(loaded, file.size),
          totalBytes: file.size,
          chunkIndex: 1,
          totalChunks: 1,
          chunkSize: file.size,
        }),
    });
    return handleResponse<DocumentItem>(res);
  },

  uploadDocumentChunked: async (
    file: File,
    onProgress?: (
      percentage: number,
      currentChunk: number,
      totalChunks: number,
      info: UploadProgressInfo
    ) => void,
    title?: string,
    year?: number,
    chunkSize: number = UPLOAD_CHUNK_SIZE, // chunking is for resilience (a dropped connection only costs
    // one slice) AND, on Cloud Run specifically, a real payload ceiling -- see UPLOAD_CHUNK_SIZE above
    options?: {
      signal?: AbortSignal;
      onUploadId?: (uploadId: string) => void;
      batchId?: string;
      clientItemId?: string;
    }
  ): Promise<DocumentItem> => {
    const signal = options?.signal;
    const uploadId =
      typeof crypto !== 'undefined' && crypto.randomUUID
        ? crypto.randomUUID()
        : `upl_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
    options?.onUploadId?.(uploadId);
    const totalChunks = Math.ceil(file.size / chunkSize);

    // Bytes sent so far for each slice (several are in flight at once), so progress is the sum.
    const sentPerSlice = new Map<number, number>();
    const report = (chunkIndex: number, sliceBytes: number) => {
      sentPerSlice.set(chunkIndex, sliceBytes);
      if (!onProgress) return;
      let total = 0;
      sentPerSlice.forEach((v) => { total += v; });
      const sent = Math.min(total, file.size);
      const pct = file.size > 0 ? Math.round((sent / file.size) * 100) : 0;
      onProgress(pct, Math.min(totalChunks, sentPerSlice.size), totalChunks, {
        bytesSent: sent,
        totalBytes: file.size,
        chunkIndex: Math.min(totalChunks, sentPerSlice.size),
        totalChunks,
        chunkSize,
      });
    };

    // Every slice shares one abort signal: a cancel, or the first slice that fails for good, stops the others.
    const group = new AbortController();
    const onOuterAbort = () => group.abort();
    if (signal) {
      if (signal.aborted) group.abort();
      else signal.addEventListener('abort', onOuterAbort, { once: true });
    }
    const groupSignal = group.signal;

    // The deck comes back from whichever slice finished the upload (usually the last one sent, but with several in
    // flight any of them can be the one that completes it).
    let finished: DocumentItem | null = null;

    const sendSlice = async (chunkIndex: number): Promise<void> => {
      if (groupSignal.aborted) throw makeAbortError();

      const start = chunkIndex * chunkSize;
      const end = Math.min(start + chunkSize, file.size);
      const chunkBlob = file.slice(start, end);
      report(chunkIndex, 0);

      const formData = new FormData();
      formData.append('chunk', chunkBlob, file.name);
      formData.append('upload_id', uploadId);
      formData.append('chunk_index', chunkIndex.toString());
      formData.append('total_chunks', totalChunks.toString());
      formData.append('filename', file.name);
      if (title) formData.append('title', title);
      if (year) formData.append('year', year.toString());
      if (options?.batchId) formData.append('batch_id', options.batchId);
      if (options?.clientItemId) formData.append('client_item_id', options.clientItemId);

      // Attempt upload with exponential backoff (0.8s, 2s, 4s, 8s, 15s, 30s) up to 6 attempts.
      // A true cancellation (abort signal, or 409 {"code": "upload_cancelled"}) is never retried.
      // 425 ("slice_not_ready") or 5xx/network errors retry with backoff.
      const BACKOFF_DELAYS = [800, 2000, 4000, 8000, 15000, 30000];
      let res: Response | null = null;
      let lastError: unknown = null;
      for (let attempt = 0; attempt < BACKOFF_DELAYS.length; attempt++) {
        try {
          res = await xhrPost(`${getUploadApiBase()}/documents/upload-chunk`, formData, {
            signal: groupSignal,
            onUploadProgress: (loaded) => report(chunkIndex, Math.min(loaded, end - start)),
          });
          if (res.ok) break;
          const errText = await res.text();
          if (res.status === 409) {
            let isCancelled = false;
            try {
              const parsed = JSON.parse(errText);
              if (parsed.code === 'upload_cancelled' || (parsed.detail && (parsed.detail.code === 'upload_cancelled' || parsed.detail === 'Upload was cancelled.'))) {
                isCancelled = true;
              }
            } catch {
              if (errText.includes('upload_cancelled') || errText.includes('cancelled')) isCancelled = true;
            }
            if (isCancelled) throw makeAbortError();
          }
          lastError = new Error(errText || `HTTP ${res.status}`);
        } catch (netErr) {
          if (isAbortError(netErr)) throw netErr;
          lastError = netErr;
        }
        await new Promise((r) => setTimeout(r, BACKOFF_DELAYS[attempt]));
        if (groupSignal.aborted) throw makeAbortError();
      }

      if (!res || !res.ok) {
        throw lastError || new Error(`Failed to upload chunk ${chunkIndex + 1} after ${BACKOFF_DELAYS.length} attempts`);
      }

      const data = await res.json();
      report(chunkIndex, end - start);
      if (data && (data.document || data.status === 'COMPLETED')) {
        finished = (data.document ?? data) as DocumentItem;
      }
    };

    try {
      // Slice 0 goes alone: it creates the upload on the server, which the other slices then join.
      await sendSlice(0);
      let next = 1;
      let failure: unknown = null;
      const worker = async () => {
        while (next < totalChunks && !failure && !groupSignal.aborted) {
          const index = next++;
          try {
            await sendSlice(index);
          } catch (e) {
            if (!failure) failure = e;
            group.abort();               // stop the slices still in flight
            return;
          }
        }
      };
      await Promise.all(Array.from({ length: Math.min(UPLOAD_PARALLEL_SLICES, Math.max(0, totalChunks - 1)) }, worker));
      if (failure) {
        // A real cancel by the caller is reported as such; otherwise the slice that failed first explains why.
        if (signal?.aborted) throw makeAbortError();
        throw failure;
      }
    } finally {
      signal?.removeEventListener('abort', onOuterAbort);
    }

    if (signal?.aborted) throw makeAbortError();
    if (!finished) throw new Error('Upload completed without receiving document acknowledgment');
    return finished;
  },

  /** Cancel a chunked upload that is still sending slices: the server deletes what it already received. */
  cancelChunkedUpload: async (uploadId: string): Promise<{ status: string }> => {
    const res = await fetch(`${getUploadApiBase()}/documents/upload-chunk/${encodeURIComponent(uploadId)}`, {
      method: 'DELETE',
      keepalive: true,
    });
    return handleResponse<{ status: string }>(res);
  },

  /** Cancel ingestion of an uploaded deck: the pipeline stops, then everything it created is removed. */
  cancelIngestion: async (id: string): Promise<{ status: string }> => {
    const res = await fetch(`${getApiBase()}/documents/${id}/cancel`, { method: 'POST' });
    return handleResponse<{ status: string }>(res);
  },

  deleteDocument: async (id: string): Promise<{ message: string }> => {
    const res = await fetch(`${getApiBase()}/documents/${id}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(res);
  },

  // Questions / Knowledge Base Vault
  getTopics: async (): Promise<TopicItem[]> => {
    const res = await fetch(`${getApiBase()}/questions/topics`, { cache: 'no-store' });
    return handleResponse<TopicItem[]>(res);
  },

  getTopicSummary: async (topic: string): Promise<TopicSummary> => {
    const res = await fetch(`${getApiBase()}/questions/topics/${encodeURIComponent(topic)}/summary`, { cache: 'no-store' });
    return handleResponse<TopicSummary>(res);
  },

  searchQuestions: async (params: QuestionSearchParams): Promise<HistoricalQuestion[]> => {
    const res = await fetch(`${getApiBase()}/questions?${buildQuestionSearchQuery(params)}`, {
      cache: 'no-store',
      signal: params.signal,
    });
    return handleResponse<HistoricalQuestion[]>(res);
  },

  // Same search, plus how many rows match in total (X-Total-Count; null when the server cannot say, e.g. semantic search).
  searchQuestionsPage: async (
    params: QuestionSearchParams
  ): Promise<{ items: HistoricalQuestion[]; total: number | null }> => {
    const res = await fetch(`${getApiBase()}/questions?${buildQuestionSearchQuery(params)}`, {
      cache: 'no-store',
      signal: params.signal,
    });
    const items = await handleResponse<HistoricalQuestion[]>(res);
    const raw = res.headers.get('X-Total-Count');
    const total = raw !== null && raw !== '' && Number.isFinite(Number(raw)) ? Number(raw) : null;
    return { items, total };
  },

  getDuplicateCandidates: async (): Promise<HistoricalQuestion[]> => {
    const res = await fetch(`${getApiBase()}/questions/duplicates`, { cache: 'no-store' });
    return handleResponse<HistoricalQuestion[]>(res);
  },

  getDuplicateCount: async (): Promise<{ count: number }> => {
    const res = await fetch(`${getApiBase()}/questions/duplicates/count`, { cache: 'no-store' });
    return handleResponse<{ count: number }>(res);
  },

  getReviewCandidates: async (
    signal?: AbortSignal,
    offset = 0,
    limit = 100,
    kind?: 'all' | 'format' | 'tag',
    questionFormat?: string,
    roundType?: string,
  ): Promise<HistoricalQuestion[]> => {
    const kindQs = kind && kind !== 'all' ? `&kind=${encodeURIComponent(kind)}` : '';
    const fmtQs = questionFormat ? `&question_format=${encodeURIComponent(questionFormat)}` : '';
    const res = await fetch(`${getApiBase()}/questions/needs-review?limit=${limit}&offset=${offset}${kindQs}${fmtQs}${roundType ? `&round_type=${encodeURIComponent(roundType)}` : ''}`, { cache: 'no-store', signal });
    return handleResponse<HistoricalQuestion[]>(res);
  },

  // Read-only bank health: anomaly counts per rule with examples and the worst decks.
  getAnomalySummary: async (signal?: AbortSignal): Promise<AnomalySummary> => {
    const res = await fetch(`${getApiBase()}/questions/anomalies/summary`, { cache: 'no-store', signal });
    return handleResponse<AnomalySummary>(res);
  },

  // With a format, the counts cover only that format (the tab badges use the unfiltered counts).
  getReviewCounts: async (
    questionFormat?: string,
    signal?: AbortSignal,
    roundType?: string,
  ): Promise<{ count: number; format_count: number; tag_count: number }> => {
    const qs = new URLSearchParams();
    if (questionFormat) qs.append('question_format', questionFormat);
    if (roundType) qs.append('round_type', roundType);
    const res = await fetch(`${getApiBase()}/questions/needs-review/count${qs.size ? `?${qs}` : ''}`, { cache: 'no-store', signal });
    return handleResponse<{ count: number; format_count: number; tag_count: number }>(res);
  },

  getReviewCount: async (): Promise<number> => {
    const data = await api.getReviewCounts();
    return data.count;
  },

  getNeedsReviewCounts: async (signal?: AbortSignal): Promise<NeedsReviewCounts> => {
    const res = await fetch(`${getApiBase()}/held-decks/counts`, {
      cache: 'no-store',
      credentials: 'include',
      signal,
    });
    return handleResponse<NeedsReviewCounts>(res);
  },

  listHeldDecks: async (status?: string, signal?: AbortSignal): Promise<HeldDeckItem[]> => {
    const qs = `?limit=500${status ? `&status=${encodeURIComponent(status)}` : ''}`;
    const res = await fetch(`${getApiBase()}/held-decks${qs}`, {
      cache: 'no-store',
      credentials: 'include',
      signal,
    });
    return handleResponse<HeldDeckItem[]>(res);
  },

  getHeldDeck: async (id: string, signal?: AbortSignal): Promise<HeldDeckDetail> => {
    const res = await fetch(`${getApiBase()}/held-decks/${encodeURIComponent(id)}`, {
      cache: 'no-store',
      credentials: 'include',
      signal,
    });
    return handleResponse<HeldDeckDetail>(res);
  },

  getHeldDeckSourceUrl: (id: string): string =>
    `${getApiBase()}/held-decks/${encodeURIComponent(id)}/source`,

  rerunHeldDeck: async (id: string): Promise<HeldDeckRerunResponse> => {
    const res = await fetch(`${getApiBase()}/held-decks/${encodeURIComponent(id)}/rerun`, {
      method: 'POST',
      credentials: 'include',
    });
    return handleResponse<HeldDeckRerunResponse>(res);
  },

  salvageHeldDeck: async (
    id: string,
    candidateIds: string[],
    reason: string
  ): Promise<HeldDeckSalvageResponse> => {
    const res = await fetch(`${getApiBase()}/held-decks/${encodeURIComponent(id)}/salvage`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ candidate_ids: candidateIds, reason }),
    });
    return handleResponse<HeldDeckSalvageResponse>(res);
  },

  admitHeldDeck: async (id: string, reason: string): Promise<HeldDeckAdmitResponse> => {
    const res = await fetch(`${getApiBase()}/held-decks/${encodeURIComponent(id)}/admit`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    return handleResponse<HeldDeckAdmitResponse>(res);
  },

  deferHeldDeck: async (id: string, reason: string): Promise<HeldDeckItem> => {
    const res = await fetch(`${getApiBase()}/held-decks/${encodeURIComponent(id)}/defer`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    return handleResponse<HeldDeckItem>(res);
  },

  deleteHeldDeck: async (id: string, reason?: string): Promise<HeldDeckDeleteResponse> => {
    const qs = reason ? `?reason=${encodeURIComponent(reason)}` : '';
    const res = await fetch(`${getApiBase()}/held-decks/${encodeURIComponent(id)}${qs}`, {
      method: 'DELETE',
      credentials: 'include',
    });
    return handleResponse<HeldDeckDeleteResponse>(res);
  },

  // Arrange the Order: enter (or, with [], clear) the correct order—and optionally items/prompt/direction.
  setArrangeOrder: async (
    questionId: string,
    correctOrder: number[],
    extras?: {
      items?: { label: number; text: string; value?: string | null; image?: string | null }[];
      prompt?: string;
      direction?: 'asc' | 'desc' | null;
    },
  ): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/arrange-order`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        correct_order: correctOrder,
        ...(extras?.items ? { items: extras.items } : {}),
        ...(extras?.prompt !== undefined ? { prompt: extras.prompt } : {}),
        ...(extras?.direction !== undefined ? { direction: extras.direction } : {}),
      }),
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  // A person has checked a flagged format reading: it leaves the review queue.
  acceptFormatReview: async (questionId: string): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/accept-format-review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  acceptReview: async (questionId: string): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/accept-review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  resolveDuplicate: async (
    questionId: string,
    action: 'CONFIRM_DUPLICATE' | 'DISMISS_UNIQUE' | 'MERGE',
    notes?: string,
    keep?: 'EXISTING' | 'CANDIDATE'
  ): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/resolve-duplicate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, notes, keep }),
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  // SharePoint & Job Queue Integration
  getSharePointStatus: async (): Promise<SharePointSyncStatus> => {
    const res = await fetch(`${getApiBase()}/sharepoint/status`, { cache: 'no-store' });
    return handleResponse<SharePointSyncStatus>(res);
  },

  triggerSharePointSync: async (driveId?: string): Promise<SharePointSyncResponse> => {
    const url = driveId ? `${getApiBase()}/sharepoint/sync?drive_id=${encodeURIComponent(driveId)}` : `${getApiBase()}/sharepoint/sync`;
    const res = await fetch(url, {
      method: 'POST',
    });
    return handleResponse<SharePointSyncResponse>(res);
  },

  listSharePointFiles: async (
    sync_status?: string,
    opts?: { limit?: number; offset?: number; importedOnly?: boolean }
  ): Promise<{ total: number; files: SharePointFileItem[] }> => {
    const q = new URLSearchParams();
    if (sync_status) q.set('sync_status', sync_status);
    if (opts?.limit) q.set('limit', String(opts.limit));
    if (opts?.offset !== undefined) q.set('offset', String(opts.offset));
    if (opts?.importedOnly) q.set('imported_only', 'true');
    const qs = q.toString();
    const url = `${getApiBase()}/sharepoint/files${qs ? `?${qs}` : ''}`;
    const res = await fetch(url, { cache: 'no-store' });
    return handleResponse<{ total: number; files: SharePointFileItem[] }>(res);
  },

  requeueSharePointFile: async (fileId: string): Promise<RequeueResponse> => {
    const res = await fetch(`${getApiBase()}/sharepoint/files/${fileId}/re-queue`, {
      method: 'POST',
    });
    return handleResponse<RequeueResponse>(res);
  },

  backfillSharePointCreatedDates: async (): Promise<{ updated: number; remaining: number }> => {
    const res = await fetch(`${getApiBase()}/sharepoint/files/backfill-created`, {
      method: 'POST',
    });
    return handleResponse<{ updated: number; remaining: number }>(res);
  },

  getJobs: async (status?: string, sourceType?: string): Promise<{ total: number; jobs: IngestionJobItem[] }> => {
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    if (sourceType) params.set('source_type', sourceType);
    const qs = params.toString();
    const url = qs ? `${getApiBase()}/jobs?${qs}` : `${getApiBase()}/jobs`;
    const res = await fetch(url, { cache: 'no-store' });
    return handleResponse<{ total: number; jobs: IngestionJobItem[] }>(res);
  },

  listJobs: async (status?: string, sourceType?: string): Promise<{ total: number; jobs: IngestionJobItem[] }> => {
    return api.getJobs(status, sourceType);
  },

  processNextJob: async (): Promise<JobActionResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/process-next`, {
      method: 'POST',
    });
    return handleResponse<JobActionResponse>(res);
  },

  retryJob: async (jobId: string, options?: { signal?: AbortSignal }): Promise<JobRetryResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/${jobId}/retry`, {
      method: 'POST',
      signal: options?.signal,
    });
    return handleResponse<JobRetryResponse>(res);
  },

  createUploadBatch: async (
    payload: BatchRegisterPayload,
    options?: { signal?: AbortSignal }
  ): Promise<BatchRegisterResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/upload-batch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: options?.signal,
    });
    return handleResponse<BatchRegisterResponse>(res);
  },

  getUploadBatch: async (
    batchId: string,
    options?: { signal?: AbortSignal }
  ): Promise<BatchStatusResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/upload-batch/${batchId}`, {
      signal: options?.signal,
    });
    return handleResponse<BatchStatusResponse>(res);
  },

  getActiveUploadBatch: async (
    options?: { signal?: AbortSignal }
  ): Promise<ActiveBatchResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/upload-batches/active?client_id=${encodeURIComponent(getClientId())}`, {
      signal: options?.signal,
    });
    return handleResponse<ActiveBatchResponse>(res);
  },

  sendBatchHeartbeat: async (batchId: string): Promise<{ status: string }> => {
    const res = await fetch(`${getApiBase()}/jobs/upload-batch/${encodeURIComponent(batchId)}/heartbeat`, {
      method: 'POST',
    });
    return handleResponse<{ status: string }>(res);
  },

  cancelPendingBatch: async (
    batchId: string,
    options?: { signal?: AbortSignal }
  ): Promise<CancelPendingResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/upload-batch/${batchId}/cancel-pending`, {
      method: 'POST',
      signal: options?.signal,
    });
    return handleResponse<CancelPendingResponse>(res);
  },

  cancelBatch: async (
    batchId: string,
    options?: { signal?: AbortSignal }
  ): Promise<CancelPendingResponse> => {
    const res = await fetch(`${getApiBase()}/jobs/upload-batch/${batchId}/cancel`, {
      method: 'POST',
      signal: options?.signal,
    });
    return handleResponse<CancelPendingResponse>(res);
  },

  cancelJob: async (
    jobId: string,
    options?: { signal?: AbortSignal }
  ): Promise<{ message: string }> => {
    const res = await fetch(`${getApiBase()}/jobs/${jobId}/cancel`, {
      method: 'POST',
      signal: options?.signal,
    });
    return handleResponse<{ message: string }>(res);
  },

  updateQuestionTags: async (
    questionId: string,
    tags: string[],
    topics?: string[],
    topic?: string,
    subtopic?: string
  ): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tags, topics, topic, subtopic }),
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  // ---- Edit images: upload new pictures (not attached yet), then save the lists the question should have.
  uploadQuestionImages: async (questionId: string, files: File[]): Promise<string[]> => {
    const form = new FormData();
    files.forEach((f) => form.append('files', f));
    const res = await fetch(`${getApiBase()}/questions/${questionId}/images`, { method: 'POST', body: form });
    const data = await handleResponse<{ urls: string[] }>(res);
    return data.urls;
  },

  // One of the question's own pictures, fetched through the API so the picture editor can draw it on a canvas and
  // export the result (a browser refuses to export a canvas holding a picture from another site, such as the R2 CDN).
  getQuestionImageSource: async (questionId: string, url: string): Promise<Blob> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/image-source?url=${encodeURIComponent(url)}`);
    if (!res.ok) {
      let message = `Could not open the picture (HTTP ${res.status})`;
      try {
        const body = await res.json();
        if (body?.detail) message = String(body.detail);
      } catch { /* not JSON */ }
      throw new Error(message);
    }
    return res.blob();
  },

  // `connect`: the question is a Connect question, so questionImages are its numbered clue pictures and are saved into
  // the question itself (clue_images). Otherwise they are the plain question-picture list.
  updateQuestionImages: async (
    questionId: string,
    questionImages: string[],
    answerImages: string[],
    connect = false,
  ): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(connect
        ? { clue_images: questionImages, answer_images: answerImages }
        : { question_images: questionImages, answer_images: answerImages }),
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  // ---- Edit Tags (v6)
  getQuestionDetail: async (questionId: string): Promise<QuestionDetail> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/detail`, { cache: 'no-store' });
    return handleResponse<QuestionDetail>(res);
  },

  updateQuestionMeta: async (questionId: string, changes: Record<string, unknown>): Promise<QuestionDetail> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/meta`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ changes, actor: 'web' }),
    });
    return handleResponse<QuestionDetail>(res);
  },

  updateTopicPaths: async (questionId: string, paths: TopicPath[]): Promise<QuestionDetail> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/topic-paths`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        paths: paths.map((p) => ({ l1: p.l1, l2: p.l2 || null, keywords: p.keywords })),
        actor: 'web',
      }),
    });
    return handleResponse<QuestionDetail>(res);
  },

  updateHashtags: async (questionId: string, hashtags: string[]): Promise<QuestionDetail> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/hashtags`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ hashtags, actor: 'web' }),
    });
    return handleResponse<QuestionDetail>(res);
  },

  patchRepeat: async (
    questionId: string,
    repeatId: string,
    body: { quiz_name?: string; round_number?: number; question_in_round?: number; question_number?: number }
  ): Promise<RepeatEntry> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/repeats/${repeatId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...body, actor: 'web' }),
    });
    return handleResponse<RepeatEntry>(res);
  },

  deleteRepeat: async (questionId: string, repeatId: string): Promise<{ repeated: RepeatEntry[] }> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/repeats/${repeatId}?actor=web`, {
      method: 'DELETE',
    });
    return handleResponse<{ repeated: RepeatEntry[] }>(res);
  },

  getQuestionHistory: async (questionId: string): Promise<EditHistoryItem[]> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/history`, { cache: 'no-store' });
    return handleResponse<EditHistoryItem[]>(res);
  },

  retagQuestion: async (questionId: string, force = false): Promise<QuestionDetail> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/retag?force=${force}`, { method: 'POST' });
    return handleResponse<QuestionDetail>(res);
  },

  getTaxonomyV6: async (): Promise<TaxonomyV6> => {
    const res = await fetch(`${getApiBase()}/taxonomy`, { cache: 'no-store' });
    return handleResponse<TaxonomyV6>(res);
  },

  updateDeckMeta: async (documentId: string, changes: Record<string, unknown>): Promise<DeckMeta> => {
    const res = await fetch(`${getApiBase()}/documents/${documentId}/deck-meta`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ changes, actor: 'web' }),
    });
    return handleResponse<DeckMeta>(res);
  },

  updateQuestionContent: async (
    questionId: string,
    body: { question_text?: string; answer?: string; difficulty?: string; visual_clues?: string }
  ): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  addQuestionTag: async (questionId: string, tag: string): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/tags?tag=${encodeURIComponent(tag)}`, {
      method: 'POST',
    });
    return handleResponse<HistoricalQuestion>(res);
  },

  deleteQuestionTag: async (questionId: string, tagName: string): Promise<HistoricalQuestion> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}/tags/${encodeURIComponent(tagName)}`, {
      method: 'DELETE',
    });
    return handleResponse<HistoricalQuestion>(res);
  },


  getVaultTags: async (topic?: string): Promise<TagItem[]> => {
    const q = topic ? `?topic=${encodeURIComponent(topic)}` : '';
    const res = await fetch(`${getApiBase()}/questions/tags${q}`, { cache: 'no-store' });
    return handleResponse<TagItem[]>(res);
  },

  getTagPreview: async (topic?: string, tags?: string[]): Promise<TagPreviewResponse> => {
    const params = new URLSearchParams();
    if (topic) params.append('topic', topic);
    if (tags && tags.length > 0) params.append('tags', tags.join(','));
    const res = await fetch(`${getApiBase()}/questions/tag-preview?${params.toString()}`, { cache: 'no-store' });
    return handleResponse<TagPreviewResponse>(res);
  },

  // Quizzes
  generateQuiz: async (payload: {
    topic: string;
    subtopic?: string;
    quiz_format?: string;
    audience_type?: string;
    grades?: number[];
    age_range?: string;
    grade_min?: number;
    grade_max?: number;
    difficulty?: string;
    difficulty_distribution?: Record<string, number>;
    question_count: number;
    question_types: string[];
    generation_mode: string;
    tags?: string[];
    personality?: string;
    style?: string;
    raw_prompt?: string;
  }): Promise<Quiz> => {
    const res = await fetch(`${getApiBase()}/quizzes/generate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    return handleResponse<Quiz>(res);
  },

  listQuizzes: async (): Promise<Quiz[]> => {
    const res = await fetch(`${getApiBase()}/quizzes`, { cache: 'no-store' });
    return handleResponse<Quiz[]>(res);
  },

  getQuiz: async (id: string): Promise<Quiz> => {
    const res = await fetch(`${getApiBase()}/quizzes/${id}`, { cache: 'no-store' });
    return handleResponse<Quiz>(res);
  },

  deleteQuiz: async (id: string): Promise<{ message: string }> => {
    const res = await fetch(`${getApiBase()}/quizzes/${id}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(res);
  },

  renameQuiz: async (id: string, title: string): Promise<Quiz> => {
    const res = await fetch(`${getApiBase()}/quizzes/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    });
    return handleResponse<Quiz>(res);
  },

  updateQuestion: async (
    questionId: string,
    data: Partial<GeneratedQuestion>
  ): Promise<GeneratedQuestion> => {
    const res = await fetch(`${getApiBase()}/quizzes/questions/${questionId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    return handleResponse<GeneratedQuestion>(res);
  },

  executeQuestionAction: async (
    questionId: string,
    action: 'regenerate' | 'make_easier' | 'make_harder' | 'generate_similar',
    customInstruction?: string
  ): Promise<GeneratedQuestion> => {
    const res = await fetch(`${getApiBase()}/quizzes/questions/${questionId}/action`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, custom_instruction: customInstruction }),
    });
    return handleResponse<GeneratedQuestion>(res);
  },

  deleteQuestion: async (questionId: string): Promise<{ message: string }> => {
    const res = await fetch(`${getApiBase()}/quizzes/questions/${questionId}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(res);
  },

  deleteQuestionFromBank: async (questionId: string): Promise<{ status: string; message: string }> => {
    const res = await fetch(`${getApiBase()}/questions/${questionId}`, {
      method: 'DELETE',
    });
    return handleResponse<{ status: string; message: string }>(res);
  },

  clearQuestionBank: async (documentId?: string): Promise<{ status: string; deleted_count: number; message: string }> => {
    const url = documentId
      ? `${getApiBase()}/questions?document_id=${encodeURIComponent(documentId)}`
      : `${getApiBase()}/questions?all=true`;
    const res = await fetch(url, {
      method: 'DELETE',
    });
    return handleResponse<{ status: string; deleted_count: number; message: string }>(res);
  },

  exportQuizUrl: (quizId: string, format: 'json' | 'csv' | 'pptx', options?: ExportOptions): string => {
    let url = `${getApiBase()}/quizzes/${quizId}/export?format=${format}`;
    if (format === 'pptx') {
      const quizType = options?.quizType || (options?.theme === 'corporate' ? 'corporate' : 'school');
      url += `&quiz_type=${encodeURIComponent(quizType)}`;
      if (options?.campusEdition) url += `&campus_edition=${encodeURIComponent(options.campusEdition)}`;
      if (options?.prizeMoney) url += `&prize_money=${encodeURIComponent(options.prizeMoney)}`;
      if (options?.customTitle) url += `&custom_title=${encodeURIComponent(options.customTitle)}`;
      if (options?.customSubtitle) url += `&custom_subtitle=${encodeURIComponent(options.customSubtitle)}`;
      if (options?.includeSocialSlides !== undefined) url += `&include_social_slides=${options.includeSocialSlides}`;
      if (options?.showAnswerDivider !== undefined) url += `&show_answer_divider=${options.showAnswerDivider}`;
      if (options?.templateId) url += `&template_id=${encodeURIComponent(options.templateId)}`;
    }
    return url;
  },

  exportQuizDirect: async (
    quiz: Quiz,
    format: 'json' | 'csv' | 'pptx' = 'pptx',
    options?: ExportOptions
  ): Promise<Blob> => {
    const res = await _fetchExportResponse(quiz, format, options);
    const contentType = res.headers?.get?.('content-type') || '';
    if (contentType.includes('application/json')) {
      const data = await res.json();
      if (data?.download_url) {
        const dlRes = await globalThis.fetch(data.download_url);
        if (!dlRes.ok) {
          throw new Error(`Export download failed (${dlRes.status}). Please try again.`);
        }
        return await dlRes.blob();
      }
    }
    return await res.blob();
  },
};

async function _fetchExportResponse(
  quiz: Quiz,
  format: 'json' | 'csv' | 'pptx' = 'pptx',
  options?: ExportOptions
): Promise<Response> {
  const params = new URLSearchParams({ format });
  if (format === 'pptx') {
    const quizType = options?.quizType || (options?.theme === 'corporate' ? 'corporate' : 'school');
    params.append('quiz_type', quizType);
    if (options?.campusEdition) params.append('campus_edition', options.campusEdition);
    if (options?.prizeMoney) params.append('prize_money', options.prizeMoney);
    if (options?.customTitle) params.append('custom_title', options.customTitle);
    if (options?.customSubtitle) params.append('custom_subtitle', options.customSubtitle);
    if (options?.includeSocialSlides !== undefined) params.append('include_social_slides', String(options.includeSocialSlides));
    if (options?.showAnswerDivider !== undefined) params.append('show_answer_divider', String(options.showAnswerDivider));
    if (options?.templateId) params.append('template_id', options.templateId);
  }
  const queryStr = params.toString();

  // 1. Try GET /quizzes/{id}/export first
  try {
    const getRes = await fetch(`${getApiBase()}/quizzes/${quiz.id}/export?${queryStr}`);
    if (getRes.ok) {
      return getRes;
    }
    // Only a missing server copy (404) warrants re-sending the quiz; any other failure would just
    // make the server build the same slow PPTX a second time.
    if (getRes.status !== 404) {
      throw new Error(`Export request failed (${getRes.status}). Please try again.`);
    }
  } catch (err) {
    if (err instanceof Error && err.message.startsWith('Export request failed')) throw err;
    // Network trouble or missing server copy: fall back to POST
  }

  // 2. Fallback to POST /quizzes/export with full quiz payload
  const postRes = await fetch(`${getApiBase()}/quizzes/export?${queryStr}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(quiz),
  });
  if (!postRes.ok) {
    throw new Error(`Export request failed (${postRes.status}): ${postRes.statusText}`);
  }
  return postRes;
}

export interface ExportOptions {
  quizType?: 'school' | 'corporate' | 'minimalist' | 'qshala_school';
  templateCategory?: 'qshala' | 'zsv';
  templateId?: string;
  theme?: string;
  campusEdition?: string;
  prizeMoney?: string;
  customTitle?: string;
  customSubtitle?: string;
  includeSocialSlides?: boolean;
  showAnswerDivider?: boolean;
}

export async function downloadQuizFile(
  quiz: Quiz,
  format: 'json' | 'csv' | 'pptx' = 'pptx',
  options?: ExportOptions
): Promise<void> {
  const res = await _fetchExportResponse(quiz, format, options);
  const ext = format === 'pptx' ? 'pptx' : format;
  const cleanTitle = (quiz.title || 'qshala_quiz')
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_|_$/g, '');
  const fallbackName = `${cleanTitle || 'qshala_quiz'}.${ext}`;

  const contentType = res.headers?.get?.('content-type') || '';
  if (contentType.includes('application/json')) {
    const data = await res.json();
    if (data?.download_url) {
      const a = document.createElement('a');
      a.href = data.download_url;
      a.download = data.filename || fallbackName;
      a.rel = 'noopener';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      return;
    }
  }

  const blob = await res.blob();
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fallbackName;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => window.URL.revokeObjectURL(url), 5000);
}


// ---------------------------------------------------------------- QShala tagging
// Thin wrappers over backend/app/routers/qshala_tagging.py.
import type { QshalaTag, QshalaTagHistory, QshalaHumanTagInput, QshalaTaxonomy, QshalaSearchResponse } from './types';

export async function runQshalaTagger(questionId: string, actor = 'web'): Promise<QshalaTag> {
  const base = getApiBase();
  const r = await fetch(`${base}/qshala/tag/${encodeURIComponent(questionId)}?actor=${encodeURIComponent(actor)}`, { method: 'POST' });
  if (!r.ok) throw new Error(`Tagger failed (${r.status})`);
  return r.json();
}

export async function getQshalaTagHistory(questionId: string): Promise<QshalaTagHistory> {
  const base = getApiBase();
  const r = await fetch(`${base}/qshala/tag/${encodeURIComponent(questionId)}`);
  if (!r.ok) throw new Error(`Failed to load tag history (${r.status})`);
  return r.json();
}

export async function submitQshalaHumanTag(questionId: string, body: QshalaHumanTagInput): Promise<QshalaTag> {
  const base = getApiBase();
  const r = await fetch(`${base}/qshala/tag/${encodeURIComponent(questionId)}/human`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`Save failed (${r.status})`);
  return r.json();
}

export async function getQshalaReviewQueue(limit = 50): Promise<QshalaTag[]> {
  const base = getApiBase();
  const r = await fetch(`${base}/qshala/review-queue?limit=${limit}`);
  if (!r.ok) throw new Error(`Review queue load failed (${r.status})`);
  return r.json();
}


export async function getQshalaTaxonomy(): Promise<QshalaTaxonomy> {
  const base = getApiBase();
  const r = await fetch(`${base}/qshala/taxonomy`);
  if (!r.ok) throw new Error(`Failed to load taxonomy (${r.status})`);
  return r.json();
}

export async function searchQshalaQuestions(params: Record<string, unknown> = {}): Promise<QshalaSearchResponse> {
  const base = getApiBase();
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') {
      qs.append(k, String(v));
    }
  }
  const r = await fetch(`${base}/qshala/questions?${qs.toString()}`);
  if (!r.ok) throw new Error(`Search failed (${r.status})`);
  return r.json();
}

// ---------------------------------------------------------------------------
// Authentication & User Management API
// ---------------------------------------------------------------------------

export interface AuthUser {
  id: string;
  email: string | null;
  username: string | null;
  display_name: string;
  team: string | null;
  team_id: string | null;
  role: 'admin' | 'member';
  status: 'active' | 'pending' | 'blocked' | 'deleted';
  provider: 'microsoft' | 'password';
  must_change_password: boolean;
  failed_logins: number;
  locked_until: string | null;
  last_login_at: string | null;
  created_at: string | null;
  created_by: string | null;
  is_seeded?: boolean;
  restored?: boolean;
}

export interface AuditLogEntry {
  id: number;
  at: string | null;
  actor_user_id: string;
  action: string;
  target_user_id: string | null;
  detail: Record<string, unknown> | null;
}

export interface ListUsersResponse {
  items: AuthUser[];
  users: AuthUser[];
  total: number;
  page: number;
  limit: number;
}

export interface ListAuditResponse {
  items: AuditLogEntry[];
  total: number;
  page: number;
  limit: number;
}

export async function getMe(): Promise<AuthUser> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/me`);
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || `Failed to fetch current user (${res.status})`);
  }
  return res.json();
}

export async function loginWithPassword(username: string, password: string): Promise<{ message: string; user: AuthUser }> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Invalid username or password');
  }
  return res.json();
}

export async function logout(): Promise<{ message: string }> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/logout`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Logout failed');
  }
  return res.json();
}

export async function changePassword(oldPassword: string, newPassword: string): Promise<{ message: string }> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/change-password`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Change password failed');
  }
  return res.json();
}

export interface DirectoryUser {
  display_name: string;
  email: string;
}

export async function getDirectoryUsers(q?: string): Promise<DirectoryUser[]> {
  const base = getApiBase();
  const qs = new URLSearchParams();
  if (q && q.trim()) qs.set('q', q.trim());
  const res = await fetch(`${base}/auth/directory${qs.toString() ? `?${qs.toString()}` : ''}`);
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to fetch directory users');
  }
  return res.json();
}

export async function listUsers(params: { team?: string; page?: number; limit?: number } = {}): Promise<ListUsersResponse> {
  const base = getApiBase();
  const qs = new URLSearchParams();
  if (params.team) qs.set('team', params.team);
  if (params.page) qs.set('page', String(params.page));
  if (params.limit) qs.set('limit', String(params.limit));
  const res = await fetch(`${base}/auth/users?${qs.toString()}`);
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to list users');
  }
  return res.json();
}

export async function createUser(data: {
  email?: string;
  username?: string;
  display_name: string;
  team_id?: string;
  role?: string;
  provider: string;
  password?: string;
  must_change_password?: boolean;
}): Promise<AuthUser> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/users`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to create user');
  }
  return res.json();
}

export async function updateUser(
  id: string,
  data: { display_name?: string; team_id?: string; role?: string; status?: string }
): Promise<AuthUser> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/users/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to update user');
  }
  return res.json();
}

export async function deleteUser(id: string): Promise<{ ok: boolean; status: string }> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/users/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to delete user');
  }
  return res.json();
}

export async function resetUserPassword(
  id: string,
  data: { new_password: string; must_change_password?: boolean }
): Promise<{ ok: boolean }> {
  const base = getApiBase();
  const res = await fetch(`${base}/auth/users/${encodeURIComponent(id)}/reset-password`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to reset password');
  }
  return res.json();
}

export async function listAuditLogs(params: { page?: number; limit?: number } = {}): Promise<ListAuditResponse> {
  const base = getApiBase();
  const qs = new URLSearchParams();
  if (params.page) qs.set('page', String(params.page));
  if (params.limit) qs.set('limit', String(params.limit));
  const res = await fetch(`${base}/auth/audit?${qs.toString()}`);
  if (!res.ok) {
    const errorBody = await res.json().catch(() => ({}));
    throw new Error(errorBody.detail || 'Failed to load audit logs');
  }
  return res.json();
}
