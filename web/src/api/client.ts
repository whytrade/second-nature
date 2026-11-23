// Thin fetch wrapper over the HTTP contract. Every path is under /api; the
// session rides the `sn_session` cookie (credentials: 'include').
import { chooseDrop } from '../lib/ignore'
import type {
  Brought, Checkpoint, DelegatePreview, Intent, RouteResult, VoiceConfig, DelegateResult, Home, Onboarding, Pack, Person, PriorField, PriorDone, ForgottenPrior, ProjectDetail, Proposal, Ref, Reviewer, TaskDetail, TaskRow,
  ChannelInfo, IntakeBatch, Reach, KeyAnswer, LlmTest, PlanRows, Provider, ScanResult, SystemFacts, UploadResult, WorkspaceInfo,
  FileSort, StoredFiles, FileLimits, ChatExport, FolderLink, FolderLinks, FoundRepos, AccessKey, JoinInfo, LinkedServers, HistoryLook, Lens, LensChoice, PlaceGroup, ScheduleFeed,
  AuthMode, AgentSessions, AnsweredAsk, AskState, DeviceAsk, DeviceKind,
  SessionComputer, SessionRow, SessionFull,
  LearnDetail, LearnOverview, LearnStatus, LearnSuggestion,
  AppBuilds, AppBuildKind, AppDevice, AppLink, Colour, GetInfo, GetState, Joined,
} from './types'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** The API is restarting: the web server answers 502 with no reason of its own,
 *  and the request never arrived, so it is safe to send again. */
const RESTART_WAITS = [400, 800, 1500, 2500]

async function req<T>(method: string, path: string, body?: unknown, tries = 0): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api${path}`, {
      method,
      credentials: 'include',
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, 'Server unreachable')
  }
  if (!res.ok) {
    let detail = ''
    try {
      const j = await res.json()
      if (j && typeof j.detail === 'string') detail = j.detail
    } catch { /* not json */ }
    if (res.status === 502 && !detail) {
      if (tries < RESTART_WAITS.length) {
        await new Promise((r) => window.setTimeout(r, RESTART_WAITS[tries]))
        return req<T>(method, path, body, tries + 1)
      }
      detail = 'Server unreachable'
    }
    throw new ApiError(res.status, detail || `${res.status} ${res.statusText}`)
  }
  if (res.status === 204) return undefined as T
  const text = await res.text()
  return (text ? JSON.parse(text) : undefined) as T
}

/** Multipart upload with progress (fetch has no upload progress; XHR does). */
function uploadFiles(files: { file: File; path: string }[], batch?: string, onProgress?: (done: number, total: number) => void): Promise<UploadResult> {
  const fd = new FormData()
  for (const f of files) { fd.append('files', f.file, f.file.name); fd.append('paths', f.path); fd.append('modified', String(f.file.lastModified || '')) }
  if (batch) fd.append('batch', batch)
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest()
    x.open('POST', '/api/files/upload')
    x.withCredentials = true
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress?.(e.loaded, e.total) }
    x.onerror = () => reject(new ApiError(0, 'Server unreachable'))
    x.onload = () => {
      let body: unknown
      try { body = JSON.parse(x.responseText) } catch { body = undefined }
      if (x.status >= 200 && x.status < 300) resolve(body as UploadResult)
      else {
        const d = body && typeof body === 'object' && typeof (body as { detail?: unknown }).detail === 'string' ? (body as { detail: string }).detail : `${x.status} ${x.statusText}`
        reject(new ApiError(x.status, d))
      }
    }
    x.send(fd)
  })
}

/** What one drop takes, asked once. */
let limits: Promise<FileLimits> | null = null
const fileLimits = () => (limits ??= req<FileLimits>('GET', '/files/limits').catch((e) => { limits = null; throw e }))

/** A drop: the most relevant files up to what one drop takes (text first, newest first);
 *  `left_out` says how many did not come in (here, and inside a dropped zip at the host).
 *  Never the whole drop refused for its size. */
async function upload(files: { file: File; path: string }[], batch?: string, onProgress?: (done: number, total: number) => void): Promise<UploadResult> {
  const { keep, left } = chooseDrop(files, await fileLimits(), (f) => ({ path: f.path, bytes: f.file.size, modified: f.file.lastModified || 0 }))
  if (!keep.length) throw new ApiError(413, `${left} ${left === 1 ? 'file' : 'files'} left out: each over what one drop takes`)
  const r = await uploadFiles(keep, batch, onProgress)
  return { ...r, left_out: left + (r.left_out ?? 0) }
}

/** A multipart POST of one file; the answer as JSON. */
async function sendFile<T>(path: string, file: File): Promise<T> {
  const fd = new FormData()
  fd.append('file', file, file.name)
  let res: Response
  try { res = await fetch(`/api${path}`, { method: 'POST', credentials: 'include', body: fd }) } catch { throw new ApiError(0, 'Server unreachable') }
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try { const j = await res.json(); if (j && typeof j.detail === 'string') detail = j.detail } catch { /* not json */ }
    throw new ApiError(res.status, detail)
  }
  return res.json()
}

/** A JSON body already encoded (the desktop app builds the agent-sessions body itself). */
async function postBytes<T>(path: string, body: ArrayBuffer): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api${path}`, { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body })
  } catch {
    throw new ApiError(0, 'Server unreachable')
  }
  if (!res.ok) {
    let detail = ''
    try { const j = await res.json(); if (j && typeof j.detail === 'string') detail = j.detail } catch { /* not json */ }
    throw new ApiError(res.status, detail || `${res.status} ${res.statusText}`)
  }
  return (await res.json()) as T
}

const get = <T>(p: string) => req<T>('GET', p)
const post = <T>(p: string, b: unknown = {}) => req<T>('POST', p, b)
const put = <T>(p: string, b: unknown) => req<T>('PUT', p, b)
const patch = <T>(p: string, b: unknown) => req<T>('PATCH', p, b)

const qs = (o: Record<string, string | number | undefined | null>) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(o)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

// ── response shapes named by the endpoint list ──
export type { Colour }
export type WorkspaceMarkInfo = { id: string | null; name: string; color: Colour | null; logo: string | null }
export type Me = {
  user: { id: string; name: string; email: string; role: string; color?: Colour | null }
  /** logo: the version of the workspace's logo, or null (its mark is made from its name) */
  tenant: { id: string; name: string; onboarded: boolean; color?: Colour | null; logo?: string | null }
}
export type ProjectSummary = Ref & {
  goal: string; status: string; progress: { done: number; total: number }; needs_you: number; in_flight: number; is_inbox: boolean
}
export type Facet = { key: string; label: string; description: string }
export type Correction = {
  /** A plain sentence; the signature is for code and is never shown. */
  id: string; label: string; signature: string; facet: string; field: string; scope_kind: string; scope_ref: string; kind: string
  from_value: unknown; to_value: unknown; support: number; total: number; last_seen_at: string
}
export type LlmSettings = {
  provider: 'fake' | 'openai_compat' | 'cli'; cli?: string; base_url: string | null; default_model: string | null
  apps: Record<string, string>; prices: Record<string, { in: number; out: number }>; key_set: boolean; connected?: boolean
}
export type Resolution = {
  decision: 'accept' | 'reject' | 'answer'; final_payload?: unknown; answer?: string; destination?: string; note?: string; via?: 'click' | 'voice'
}

export type WhenWherePatch = { day?: string; from_time?: string; to_time?: string; clear_day?: boolean; clear_time?: boolean; place?: string; clear_place?: boolean; who?: string; clear_who?: boolean }

export const api = {
  // auth
  me: () => get<Me>('/auth/me'),
  /** local_owner: this caller may start with a name alone (no email field) and open
   *  the workspaces on this computer; mail: a sign-in link can be emailed at all. */
  authMode: () => get<AuthMode>('/auth/mode'),
  signup: (b: { name: string; email?: string; org_name?: string }) => post<Me | { sent: boolean }>('/auth/signup', b),
  openWorkspace: (id: string) => post<Me>(`/auth/open/${id}`),
  /** Another device asks to come in (nothing typed): it asks, a signed-in person accepts, it takes the sign-in. */
  ask: (kind: DeviceKind) => post<AskState>('/auth/ask', { kind }),
  askState: () => get<AskState>('/auth/ask'),
  askIn: () => post<Me>('/auth/ask/in'),
  asks: () => get<{ asks: DeviceAsk[]; answered: AnsweredAsk[]; joined?: Joined[] }>('/auth/asks'),
  /** The address another device opens (this machine's network address when one is set). */
  deviceAddress: () => get<Reach>('/auth/address'),
  /** Where it runs: This computer or This network (the owner, at that computer). */
  setReach: (place: 'computer' | 'network') => post<Reach>('/auth/reach', { place }),
  acceptAsk: (id: string) => post<{ ok: boolean }>(`/auth/asks/${id}/accept`),
  turnAwayAsk: (id: string) => post<{ ok: boolean }>(`/auth/asks/${id}/turn-away`),
  undoAsk: (id: string) => post<{ ok: boolean }>(`/auth/asks/${id}/undo`),
  logout: () => post('/auth/logout'),
  // the desktop app: builds to get, the tie its first open uses, the computers it is on
  appBuilds: () => get<AppBuilds>('/app/builds'),
  /** Where a build downloads from (a plain link: the file's name carries the tie). */
  appDownload: (kind: AppBuildKind) => `/api/app/download/${kind}`,
  appTie: (b: { token?: string; kind: AppBuildKind }) => post<Me>('/app/tie', b),
  appDevice: (b: { name: string; kind: AppBuildKind }) => post<{ ok: boolean }>('/app/device', b),
  appDevices: () => get<{ devices: AppDevice[] }>('/app/devices'),
  appSignOut: (id: string) => post<{ devices: AppDevice[] }>(`/app/devices/${id}/sign-out`),
  /** A link for another computer (yours, or someone else's): made, cancelled before use,
   *  and once used said here with Remove (lib/joined.ts). */
  appLink: (forWhom: 'me' | 'someone' = 'me') => post<AppLink>('/app/links', { for_whom: forWhom }),
  appLinkLive: (id: string) => get<{ live: boolean; expires_at: string | null; joined: Joined | null }>(`/app/links/${id}`),
  cancelLink: (id: string) => post<{ ok: boolean }>(`/app/links/${id}/cancel`),
  removeLink: (id: string) => post<{ ok: boolean }>(`/app/links/${id}/remove`),
  toldLink: (id: string) => post<{ ok: boolean }>(`/app/links/${id}/told`),
  /** The link, opened on the other computer (the code in the body only). Taking it for a
   *  browser signs this browser in (`Me`); for an app it gets the download ready. */
  getPeek: (code: string) => post<GetInfo>('/app/get/peek', { code }),
  getTake: (code: string, got: AppBuildKind | DeviceKind, name?: string) => post<Me | GetState>('/app/get/take', { code, got, name: name ?? '' }),
  getState: () => get<GetState>('/app/get/state'),
  getDownload: '/api/app/get/download',

  // connect: your agent's keys (the secret is in the create answer only); a join link opened
  accessKeys: () => get<{ keys: AccessKey[] }>('/access-keys'),
  createAccessKey: (b: { name: string; scope: AccessKey['scope'] }) => post<{ key: AccessKey; secret: string }>('/access-keys', b),
  revokeAccessKey: (id: string) => post<{ keys: AccessKey[] }>(`/access-keys/${id}/revoke`),
  // plug in tools: link a tool server by address (its key is write-only)
  linkedServers: () => get<LinkedServers>('/linked-servers'),
  linkServer: (b: { name: string; url: string; key?: string }) => post<LinkedServers>('/linked-servers', b),
  refreshServer: (id: string) => post<LinkedServers>(`/linked-servers/${id}/refresh`),
  unlinkServer: (id: string) => post<LinkedServers>(`/linked-servers/${id}/unlink`),
  seenTool: (serverId: string, toolId: string) => post<LinkedServers>(`/linked-servers/${serverId}/tools/${toolId}/seen`),
  joinInfo: (token: string) => get<JoinInfo>(`/auth/join/${encodeURIComponent(token)}`),
  join: (token: string, b: { name?: string; email?: string }) => post<Me | { sent: boolean }>(`/auth/join/${encodeURIComponent(token)}`, b),

  // home / projects
  home: () => get<Home>('/home'),
  projects: () => get<{ projects: ProjectSummary[] }>('/projects'),
  createProject: (b: { name: string; goal: string }) => post<{ project: Ref; proposal: Proposal }>('/projects', b),
  project: (id: string) => get<ProjectDetail>(`/projects/${id}`),

  // tasks
  createTask: (b: { project_id?: string; milestone_id?: string; title: string; kind: string; description?: string; spec?: unknown }) =>
    post<TaskRow>('/tasks', b),
  task: (id: string) => get<TaskDetail>(`/tasks/${id}`),
  cancelTask: (id: string) => post(`/tasks/${id}/cancel`),
  retryTask: (id: string) => post(`/tasks/${id}/retry`),
  /** A person marks the task urgent, or not. */
  setUrgent: (id: string, urgent: boolean) => post<TaskRow>(`/tasks/${id}/urgent`, { urgent }),
  /** Give the task to one of your own outside agents (a read-and-write key), or back to this app (null). */
  forAgent: (id: string, keyId: string | null) => post<TaskRow>(`/tasks/${id}/agent`, { key_id: keyId }),
  patchTask: (id: string, b: { gate_policy?: Record<string, boolean>; title?: string; milestone_id?: string | null } & WhenWherePatch) =>
    patch<TaskRow>(`/tasks/${id}`, b),

  // lenses: the same work by day or by place
  schedule: (start: string, projectId?: string) => get<ScheduleFeed>(`/lens/schedule${qs({ start, project_id: projectId })}`),
  places: (projectId?: string) => get<{ places: PlaceGroup[] }>(`/lens/places${qs({ project_id: projectId })}`),
  setLens: (lens: Lens, projectId?: string) => put<LensChoice>('/lens', { lens, project_id: projectId }),

  // proposals
  proposals: (f: { status?: string; project_id?: string; kind?: string } = {}) => get<{ proposals: Proposal[] }>(`/proposals${qs(f)}`),
  resolve: (id: string, b: Resolution) => post<{ proposal: Proposal; effects: { tasks?: TaskRow[] } }>(`/proposals/${id}/resolve`, b),
  route: (id: string, destination: string) => post<Proposal>(`/proposals/${id}/route`, { destination }),
  vote: (id: string, option: string) => post(`/proposals/${id}/vote`, { option }),
  addOption: (id: string, b: { label: string; detail?: string }) => post(`/proposals/${id}/options`, b),
  reopen: (id: string) => post<Proposal>(`/proposals/${id}/reopen`),
  later: (id: string, b: { until?: string; back?: boolean } = {}) => post<Proposal>(`/proposals/${id}/later`, b),

  // talk to the queue: a remark → intents (writes nothing); speech-to-text when the server has it
  copilotRoute: (b: { text: string; visible: string[]; focus?: string; history?: Pick<Intent, 'proposal_id' | 'action' | 'option'>[] }) =>
    post<RouteResult>('/copilot/route', b),
  voiceConfig: () => get<VoiceConfig>('/voice/config'),
  transcribe: async (clip: Blob): Promise<{ text: string }> => {
    const fd = new FormData()
    fd.append('audio', clip, 'speech.webm')
    let res: Response
    try { res = await fetch('/api/voice/transcribe', { method: 'POST', credentials: 'include', body: fd }) } catch { throw new ApiError(0, 'Server unreachable') }
    if (!res.ok) {
      let detail = `${res.status} ${res.statusText}`
      try { const j = await res.json(); if (j && typeof j.detail === 'string') detail = j.detail } catch { /* not json */ }
      throw new ApiError(res.status, detail)
    }
    return res.json()
  },

  // delegate + reviewer (the reviewer learns from your decisions; the delegate acts on the safe ones)
  delegatePreview: () => get<DelegatePreview>('/delegate/preview'),
  delegate: (proposal_ids?: string[]) => post<DelegateResult>('/delegate', proposal_ids ? { proposal_ids } : {}),
  reviewer: () => get<Reviewer>('/reviewer'),

  journal: (f: { project_id?: string; task_id?: string; limit?: number }) => get<{ checkpoints: Checkpoint[] }>(`/journal${qs(f)}`),

  // priors
  priors: () => get<{ fields: PriorField[]; facets: Facet[]; forgotten?: ForgottenPrior[] }>('/priors'),
  confirmPrior: (id: string, value?: unknown) => post<PriorDone>(`/priors/${id}/confirm`, value === undefined ? {} : { value }),
  forgetPrior: (id: string) => post<PriorDone>(`/priors/${id}/forget`),
  unconfirmPrior: (id: string) => post<PriorDone>(`/priors/${id}/unconfirm`),
  /** takes back the press whose `undo` id this is (a forget: puts the thing back) */
  undoPrior: (id: string, undo: string) => post<PriorDone>(`/priors/${id}/undo`, { action_id: undo }),
  compile: () => post<{ changed: number }>('/priors/compile'),
  feed: () => get<{ corrections: Correction[] }>('/priors/feed'),

  // packs
  packs: () => get<{ packs: Pack[] }>('/packs'),
  installPack: (key: string) => post<{ pack: Pack }>(`/packs/${key}/install`),

  // onboarding
  onboarding: () => get<Onboarding>('/onboarding'),
  onboardingStep: (step: string, body: unknown) => post<Onboarding>(`/onboarding/${step}`, body),
  // through to the workspace: depends on nothing, creates nothing
  enter: () => post<Onboarding>('/onboarding/reveal', {}),
  // Home: what was brought, read (put away, set one aside, start one, read again)
  brought: () => get<Brought>('/onboarding/brought'),
  broughtMove: (b: { hide?: boolean; aside?: string }) => post<Brought>('/onboarding/brought', b),
  startWant: (pick: string) => post<{ proposal_id: string; brought: Brought }>('/onboarding/start', { pick }),
  readAgain: () => post<Brought>('/onboarding/read', {}),
  // a piece of what was brought is not relevant, or is again
  broughtRelevant: (piece: string, relevant: boolean) => post<Brought>('/onboarding/relevant', { piece, relevant }),
  // earlier assistant use (optional source on the drop step): counted, then read only on request
  onboardingHistory: () => get<HistoryLook>('/onboarding/history'),
  readSessions: () => post<Onboarding>('/onboarding/history', { sessions: true }),
  readExport: (file: File) => sendFile<Onboarding>('/onboarding/history/export', file),
  // agent sessions found in a folder dropped on any computer: each file's opening part, read and not kept
  readAgentSessions: (files: string[]) => post<Onboarding>('/onboarding/history/sessions', { files }),
  /** The same, from the desktop app: the body it built from this computer's sessions. */
  readAgentSessionsBody: (body: ArrayBuffer) => postBytes<Onboarding>('/onboarding/history/sessions', body),

  // settings
  llm: () => get<LlmSettings>('/settings/llm'),
  putLlm: (b: Record<string, unknown>) => put<LlmSettings>('/settings/llm', b),
  people: () => get<{ people: Person[] }>('/people'),
  addPerson: (b: { name: string; title?: string }) => post<{ people: Person[] }>('/settings/people', b),
  /** Your own name and colour; the workspace's (owner only). Both answer as /auth/me. */
  putMe: (b: { name?: string; color?: Colour }) => put<Me>('/settings/me', b),
  putWorkspace: (b: { name?: string; color?: Colour }) => put<Me>('/settings/workspace', b),
  /** The workspace's logo: one PNG made on this screen (base64); Remove: none. Owner only. */
  putLogo: (png: string) => put<Me>('/settings/workspace/logo', { png }),
  removeLogo: () => req<Me>('DELETE', '/settings/workspace/logo'),
  /** The owner signs a member out everywhere: every sign-in ends, their unused links and their agents' keys stop. Not undone. */
  signOutMember: (userId: string) => post<{ ok: boolean }>(`/people/members/${encodeURIComponent(userId)}/sign-out`),
  /** What a signed-out page of one of the workspace's own links draws its mark from. */
  joinMark: (token: string) => get<WorkspaceMarkInfo>(`/mark/join/${encodeURIComponent(token)}`),
  getMark: (code: string) => post<WorkspaceMarkInfo>('/mark/get', { code }),
  llmTest: (b: { base_url?: string; model?: string; api_key?: string; cli?: string }) => post<LlmTest>('/settings/llm/test', b),
  llmModels: (b: { base_url: string; api_key?: string }) => post<{ models: string[] }>('/settings/llm/models', b),
  /** Whose a pasted key is and what it can use; no key: the saved provider's list with its stored key. */
  llmKey: (b: { api_key?: string; provider?: string }) => post<KeyAnswer>('/settings/llm/key', b),
  providers: (refresh = false) => get<{ providers: Provider[]; local_allowed: boolean; plan_allowed?: boolean; plan_here?: boolean }>(`/settings/providers${refresh ? '?refresh=1' : ''}`),
  // a plan: its rows (polled; no model call) and Log in (this machine only)
  plans: () => get<PlanRows>('/settings/plans'),
  planLogin: (key: string) => post<PlanRows>(`/settings/plans/${encodeURIComponent(key)}/login`),
  system: () => get<SystemFacts>('/settings/system'),
  channels: () => get<{ channels: ChannelInfo[] }>('/channels'),

  // dropped files + linked server folders
  upload,
  fileLimits,
  intakeBatches: () => get<{ batches: IntakeBatch[] }>('/files/intake'),
  workspace: () => get<WorkspaceInfo>('/workspace'),
  workspaceScan: (path: string) => post<ScanResult>('/workspace/scan', { path }),
  workspaceLink: (paths: string[]) => post<{ linked: WorkspaceInfo['linked'] }>('/workspace/link', { paths }),
  workspaceUnlink: (path: string) => post<{ linked: WorkspaceInfo['linked'] }>('/workspace/unlink', { path }),

  inbound: (text: string) => post<{ task?: TaskRow; proposal?: Proposal }>('/channels/web/inbound', { text }),
  downloadUrl: (artifactId: string) => `/api/artifacts/${artifactId}/download`,

  // linked folders: the token is in the create answer only
  folderLinks: () => get<FolderLinks>('/folder-links'),
  /** A folder on another computer (`name`: the token comes back once), or a repository (`address`: no token). */
  linkFolder: (b: { name?: string; address?: string; project_id?: string }) => post<{ link: FolderLink; token: string | null; host: string }>('/folder-links', b),
  unlinkFolder: (id: string) => post<FolderLinks>(`/folder-links/${id}/unlink`),
  /** Smart drop: repositories in pasted text, or a dropped repository folder's remotes. */
  foundRepos: (b: { text: string } | { config: string }) => post<FoundRepos>('/folder-links/found', b),

  // stored files; a selection put into a project (or back in the Inbox: no project)
  storedFiles: (o: { prefix?: string; sort?: FileSort; descending?: boolean; limit?: number; group?: string } = {}) => {
    const q = qs({ prefix: o.prefix, sort: o.sort, descending: o.descending === undefined ? undefined : String(o.descending), limit: o.limit })
    // the inbox's files brought in one folder ('' = brought alone)
    const g = o.group === undefined ? '' : `${q ? '&' : '?'}group=${encodeURIComponent(o.group)}`
    return get<StoredFiles>(`/files${q}${g}`)
  },
  // agent sessions brought: by computer and project, a project's sessions (newest first), one session
  agentSessionsKept: () => get<{ computers: SessionComputer[] }>('/files/agent-sessions'),
  agentSessionList: (machine: string, project: string) => get<{ sessions: SessionRow[] }>(`/files/agent-sessions/list${qs({ machine, project })}`),
  agentSession: (id: string) => get<SessionFull>(`/files/agent-sessions/${encodeURIComponent(id)}`),
  moveFiles: (artifact_ids: string[], project_id: string | null) => post<{ moved: number }>('/files/move', { artifact_ids, ...(project_id ? { project_id } : {}) }),
  // a chat export after setup: only a summary is kept
  chatExport: () => get<ChatExport>('/files/chat-export'),
  addChatExport: (file: File) => sendFile<ChatExport>('/files/chat-export', file),
  /** `forKey`: these are the sessions of a computer already here (its row's own press) */
  addAgentSessions: (files: string[], forKey?: string) => post<AgentSessions>(`/files/agent-sessions${qs({ for: forKey })}`, { files }),
  addAgentSessionsBody: (body: ArrayBuffer) => postBytes<AgentSessions>('/files/agent-sessions', body),

  // skills learned from your own sessions: tried again by the agent, decided by you
  learned: () => get<LearnOverview>('/learn'),
  learnSuggestions: () => get<{ sessions: LearnSuggestion[] }>('/learn/suggestions'),
  learning: (id: string) => get<LearnDetail>(`/learn/${encodeURIComponent(id)}`),
  learningOf: (sessionId: string) => get<{ id: string | null; status: LearnStatus | null; doing?: string }>(`/learn/session/${encodeURIComponent(sessionId)}`),
  learnFrom: (sessionId: string) => post<LearnDetail>('/learn', { session_id: sessionId }),
  learnAccept: (id: string, text?: string) => post<LearnDetail>(`/learn/${id}/accept`, text ? { text } : {}),
  learnSendBack: (id: string, words: string) => post<LearnDetail>(`/learn/${id}/send-back`, { words }),
  learnDrop: (id: string) => post<LearnDetail>(`/learn/${id}/drop`),
  learnRestore: (id: string) => post<LearnDetail>(`/learn/${id}/restore`),
  learnUnaccept: (id: string) => post<LearnDetail>(`/learn/${id}/unaccept`),
  learnResume: (id: string) => post<LearnDetail>(`/learn/${id}/resume`),
  learnEdit: (id: string, text: string) => put<LearnDetail>(`/learn/${id}/text`, { text }),
}
