// Contract types — the build contract (HTTP API section) plus the optional extras the server sends.
export type Ref = {id:string; key?:string; name:string}
/** A colour a person or the workspace is shown in (lib/marks.ts); null: none chosen, picked from the name. */
export type Colour = 'blue' | 'teal' | 'green' | 'amber' | 'coral' | 'violet' | 'graphite'
export type Person = {id:string; name:string; title?:string; kind:'human'|'agent'; user_id?:string|null; role?:'owner'|'member'|null; color?:Colour|null}
export type Checkpoint = {id:string; kind:string; summary:string; data:any; created_at:string; task_id?:string; task_ref?:string; run_id?:string}
export type TaskRow = {id:string; ref:string; kind:'research'|'build'|'ops'|'chore'; title:string;
  status:'queued'|'running'|'waiting'|'done'|'failed'|'cancelled'; stage:'plan'|'run'|'review'|'approve'|'done';
  project:Ref; milestone_id:string|null; latest_checkpoint:Checkpoint|null; created_at:string; done_at:string|null;
  tokens:number; cost_micros:number; waiting_on:string|null; stale:boolean; gate_policy:Record<string,boolean>; deferred?:boolean
  /** The optional facts a lens reads: when (a day, a time range), where (its own place or its milestone's), who. */
  milestone_name?:string|null; day?:string|null; /** a person said this one first */ urgent?:boolean; from_time?:string|null; to_time?:string|null; place?:string|null; who?:{id:string; name:string}|null
  /** The outside agent (a named key) doing it; null when this app does it. */
  agent?:{id:string; name:string}|null}
/** The same work, looked at another way. `lenses` lists only the ones that have data. */
export type Lens = 'list'|'schedule'|'places'
export type LensChoice = {lens:Lens; lenses:Lens[]}
export type ScheduleFeed = {from:string; to:string; tasks:TaskRow[]}
export type PlaceGroup = {place:string; tasks:TaskRow[]; people:string[]; done:number; next:string|null}
export type PriorChip = {field_id:string; facet:string; field:string; label:string; value:any; trust:'derived'|'confirmed'|'contested'|'stale'}
export type Proposal = {id:string; kind:'plan'|'change'|'scope'|'insight'|'risk'|'blocker'|'question'|'fact';
  verb:'Accept'|'Answer'|'Review'; title:string; body:string; category:string|null; status:'pending'|'accepted'|'rejected'|'answered'|'superseded';
  project:Ref|null; milestone:Ref|null; task:{id:string;ref:string;title:string; urgent?:boolean; day?:string|null}|null;
  payload:any; final_payload:any|null; edited:boolean|null;
  options:{key:string;label:string;detail?:string;added_by?:string}[]|null; leaning:string|null;
  votes:{option:string; person_id:string; name:string}[]; answer:string|null;
  destination:string|null; destinations:{value:string;label:string}[];   // allowed route targets
  waiting_on:string|null; source_app:string; source:{label:string;detail?:string;url?:string}|null;
  priors_used:PriorChip[]; created_at:string; decided_at:string|null
  /** The person's files this result rests on that changed after it was made (names). */
  changed_since?:string[]
  /** A result of a step of a plan: the steps before it, each with what it returned. */
  steps?:PlanStep[]}
export type PlanStep = {task_id:string; ref:string; title:string; result:string}
export type Home ={/** the desktop app's newest version per kind of computer */ apps?: Record<string, string>; needs_you:({type:'proposal'; proposal:Proposal}|{type:'stale'; task:TaskRow; minutes_silent:number})[];
  in_flight:TaskRow[]; done_today:DoneItem[];
  counts:{needs_you:number; in_flight:number; done_today:number; later?:number}
  later?:LaterItem[]; decided_today?:VoiceReceipt[]
  results?:Result[]; stats?:HomeStats; lens?:Lens; lenses?:Lens[]}
export type DoneItem = {task:TaskRow; summary:string; auto:boolean; finished_at:string; delegated?:boolean; voice?:boolean; reason?:string|null; proposal_id?:string|null
  /** Files the accepted result rests on that changed after it was accepted (names). */
  changed_since?:string[]}
/** A pending item parked until a time ("later"): not a decision. */
export type LaterItem = {proposal_id:string; kind:Proposal['kind']; title:string; until:string|null; project:{id:string;name:string}|null}
/** A decision someone spoke today that finished no task (its own receipt). */
export type VoiceReceipt = {proposal_id:string; kind:Proposal['kind']; title:string; summary:string; reason:string|null; decided_at:string; project:{id:string;name:string}|null}
export type VoiceAct = 'accept'|'reject'|'answer'|'later'|'hand_over'
/** What the router heard a remark decide about one item. The client commits it after an undo window. */
export type Intent = {proposal_id:string; kind:Proposal['kind']; title:string; action:VoiceAct; option:string|null; option_label:string|null;
  destination:string|null; note:string; confidence:number; heard:string; ambiguous:boolean; needs_confirm:boolean; why:string|null}
export type RouteResult = {intents:Intent[]; tokens:number; ms:number; source:'model'|'fallback'|'none'}
export type VoiceConfig = {server_stt:boolean; test_hooks:boolean}
/** A finished output (latest ~12 on Home). */
export type Result = {id:string; title:string; kind:'file'|'finding'|'note'; mime:string|null; url:string|null; thumb_url:string|null; summary:string|null;
  task:{id:string;ref:string;title:string}|null; project:{id:string;name:string}|null; created_at:string}
export type HomeStats = {days:string[]; decided:number[]; done:number[]; needs_you:number[]; spend_micros:number[]; delegated:number[]; reviewer?:ReviewerAgreement}
export type ReviewerAgreement = {agreement:number|null; samples:number; by_kind:{kind:string; agreement:number; samples:number}[]}
export type ReviewerScope = {kind:string; project:{id:string; name:string}|null; state:'shadow'|'earned'|'confirmed'; agreement:number|null; samples:number; weight?:number; misses:number; demoted:boolean}
export type Reviewer = ReviewerAgreement & {trust:'shadow'|'earned'|'confirmed'; scopes?:ReviewerScope[]; recent:{proposal_id:string; title:string; predicted:string; actual:string; agreed:boolean}[]}
export type DelegatePreview = {eligible:{proposal_id:string; title:string; kind:Proposal['kind']}[]; ineligible_count:number}
export type DelegateResult = {resolved:{proposal_id:string; decision:'accept'|'reject'; reason:string}[]; left:{proposal_id:string; reason:string}[]}
export type Milestone = {id:string; name:string; place?:string|null; position:number; status:'open'|'done'; progress:{done:number,total:number}; tasks:TaskRow[]}
export type ProjectDetail = {project:Ref & {goal:string;status:string}; milestones:Milestone[]; unsorted:TaskRow[];
  /** what waits here and the work still open, placed by the server's one rule */ needs_you:Proposal[]; in_flight:TaskRow[];
  to_decide:Proposal[]; insights:Proposal[] /*accepted + pending insights*/; risks:Proposal[]; blockers:Proposal[]; questions:Proposal[]; journal:Checkpoint[]; lens?:Lens; lenses?:Lens[]}
export type TaskDetail = {task:TaskRow & {description:string; spec:any; source?:string}; runs:{id:string;attempt:number;status:string;started_at:string|null;finished_at:string|null;tokens:number;cost_micros:number;error:string|null}[];
  journal:Checkpoint[]; proposals:Proposal[]; artifacts:Artifact[]}
export type Artifact = {id:string; kind:'file'|'finding'|'note'; title:string; mime:string|null; bytes:number|null; content:string|null; url:string|null; created_at:string}
export type PriorField = {id:string; facet:string; facet_label:string; field:string; label:string; mode:'hard'|'soft';
  scope_kind:'org'|'party_class'|'party'|'work_item'; scope_ref:string; scope_label:string;
  value:any /*effective*/; derived_value:any; confirmed_value:any; trust:'derived'|'confirmed'|'contested'|'stale';
  support:number; total:number; reason:string|null; evidence:{proposal_id:string; title:string}[]; compiled_at:string|null; confirmed_at:string|null; forgotten?:boolean}
/** A press on a learned thing (confirm, edit, forget, unconfirm, undo): the field as it is now; undo = the id that takes
 *  this press back (null for an undo); kept = what stays as it is, in plain sentences. */
export type PriorDone = PriorField & {undo:string|null; kept:string[]}
/** A forgotten thing that can still be put back: held = the value it had; undo = the forget to take back. */
export type ForgottenPrior = PriorField & {undo:string; held:any}
export type Pack = {key:string; name:string; description:string; version:string; installed:boolean; suggested:boolean; suggestion_field_id:string|null;
  tools:{name:string; description:string; effect:string}[]; system_deps:{name:string; ok:boolean}[];
  always_on?:boolean; why?:string|null; needs?:string[]}
/** step: start (the start screen) until the person goes through, done after. */
export type Onboarding = {step:'start'|'done'; answers:any;
  facts:PriorField[] /* derived facts compiled so far, incl. capabilities */; read:IntakeRead;
  packs:Pack[]; org_name?:string; onboarded_at?:string|null
  /** The upload batch the drop beat already holds (newest, not in a project yet): restored on reload. */
  uploads?:{batch:string; files:IntakeFile[]}|null
  /** after agent sessions were brought: how many were new and how many already here */ added?:SessionsAdded}
/** Earlier assistant use: sessions = files found on this machine (null unless the caller is on it), with the key and name its
 *  summary gets; read = what was summarised, by key (one per source, and one per computer for agent sessions). */
/** where: where a summary of imported requests goes; a dropped export is read at once only when nothing leaves now (unset · built_in). */
export type SummaryWhere = 'unset'|'built_in'|'local'|'hosted'|'client'
export type HistoryRead = {conversations:number; from?:string|null; to?:string|null; source?:'chat_export'|'agent_sessions'|string; name?:string}
export type HistoryLook = {sessions:{count:number; key:string; name:string}|null; read:Record<string,HistoryRead>; consent:string; where?:SummaryWhere}
/** A plain fact code found in the person's material; peek = the few real rows or lines behind it. */
export type Evidence = {id:string; file:string; detail:string; peek:{columns?:string[]; rows?:string[][]; lines?:string[]}}
/** A place to start, worded by the model, each part checked against what it cites. */
/** A piece of what was brought, as a guess rests on it: a project of agent sessions, a folder or repository, a chat-export topic. */
export type PieceRef = {id:string; name:string}
export type IntakeWant = {id:string; title:string; cites:string[]; why:string; needs?:string; limit?:string; pieces?:PieceRef[]}
/** What was read. status: pending (nothing read yet) | reading (under way: ask again) | ready | empty (nothing passed the checks) | no_model. */
export type IntakeRead = {status:'pending'|'reading'|'ready'|'empty'|'no_model'; files:{file:string; fact:string}[]; evidence:Evidence[];
  level:'plain'|'technical'; who:{claim:string; cites:string[]; confirmed?:boolean; pieces?:PieceRef[]}|null; wants:IntakeWant[];
  dropped:{title:string; why:string}[]}
/** What Home shows of what was brought: show = through the start screen and not put away; wants = places to start,
 *  less those started or set aside; can_read = a model is there and something new waits to be read. */
export type Brought = {show:boolean; status:IntakeRead['status']; who:IntakeRead['who']; wants:IntakeWant[];
  files:{file:string; fact:string}[]; evidence:Evidence[]; dropped:{title:string; why:string}[]; can_read:boolean
  /** what was brought, piece by piece; left_out: said not relevant, nothing brought now; pieces: how many to tell apart */
  sources?:BroughtSource[]; left_out?:PieceRef[]; pieces?:number}
/** One piece of what was brought, with whether the person said it is not relevant (off). */
export type BroughtPiece = {id:string|null; name:string; count:number; unit:string; from?:string|null; to?:string|null; off:boolean
  /** a project of agent sessions: its key in that computer's sessions, and how many of them can be read here */
  key?:string; stored?:number}
/** A folder or repository brought (itself a piece), or one computer's agent sessions / the chat export (opening to pieces).
 *  grouped false: sessions read before projects were kept. */
export type BroughtSource = {key:string; kind:'folder'|'repo'|'sessions'|'chat'; name:string; count:number; unit:string
  piece?:PieceRef; off?:boolean; grouped?:boolean; pieces?:BroughtPiece[]
  /** agent sessions: how many can be read here (ones read before sessions were kept count, but open only once brought again) */
  stored?:number}
/** One computer's agent sessions, by project (Files). */
export type SessionComputer = {key:string; name:string; count:number; stored:number; grouped:boolean; projects:BroughtPiece[]}
export type SessionRow = {id:string; title:string; opener:string; started_at:string|null; turns:number}
export type SessionTurn = {role:'user'|'assistant'; text:string; tools?:string[]}
/** One session to read; cut: it goes on past the part that was brought. */
export type SessionFull = {id:string; title:string; opener:string; machine:string; machine_key:string; project:string; project_key:string
  started_at:string|null; turns:SessionTurn[]; cut:boolean}
/** What a drop of agent sessions did: new ones, ones that grew since, ones already here as they are. */
export type SessionsAdded = {new:number; grown:number; again:number}

// ── intake, workspace, connections (onboarding + Settings) ──
export type FileKind = 'video'|'audio'|'image'|'doc'|'data'|'slides'|'code'|'edit'|'archive'|'other'
export type IntakeFile = {artifact_id:string; relative_path:string; bytes:number; kind:FileKind; mime:string
  /** the same file was already here: kept once */ again?:boolean}
/** left_out: files of the drop that did not come in, past what one drop takes (the most relevant came first). */
export type UploadResult = {batch:string; files:IntakeFile[]; skipped:string[]; left_out?:number}
export type FileLimits = {files:number; file_bytes:number; total_bytes:number}
/** A chat export added from Files: what was read (only a summary is kept) and where a summary goes; what it yields lands on Home. */
export type ChatExport = {read:{conversations:number; from?:string|null; to?:string|null}|null; consent:string; where?:SummaryWhere}
/** Agent sessions added from Files (one computer's): what was read, named by its computer; the rest as a chat export. */
export type AgentSessions = Omit<ChatExport, 'read'> & {read:HistoryRead|null; key?:string; added?:SessionsAdded|null}
export type IntakeBatch = {batch:string; files:number; bytes:number; kinds:Partial<Record<FileKind, number>>; created_at:string|null}
export type ScanFile = {relative_path:string; ext:string; bytes:number; kind:FileKind}
export type ScanAdjacent = {name:string; path:string; is_dir:boolean; count:number; kind:FileKind}
export type ScanResult = {path:string; name:string; root:string; is_dir:boolean; files:ScanFile[]; total_files:number; total_bytes:number;
  truncated:boolean; kinds:Partial<Record<FileKind, number>>; adjacent:ScanAdjacent[]}
export type WorkspaceInfo = {enabled:boolean; allowed:string[]; linked:{path:string; name:string; exists:boolean}[]}
export type Provider = {key:string; name:string; note?:string; kind:'custom'|'local'|'aggregator'|'lab'; base_url:string; placeholder:string;
  needs_key:boolean; models:string[]; key_url?:string; local:boolean; cli?:PlanRow
  /** its row's Log in is the provider's own sign-in for apps, which issues a key */ sign_in?:boolean
  /** only names a plan row: never an API-key tile */ plan_only?:boolean}
/** A plan on the server: one state, one control. Busy: setting_up · signing_in · checking. */
export type PlanState = 'signed_in'|'log_in'|'setting_up'|'signing_in'|'checking'|'not_answering'|'cannot_set_up'|'set_up_failed'
/** link: the vendor's own sign-in page, when the client printed one (this machine only). models: strongest first.
 *  plan: the plan the signed-in account is on, as the client's own status reports it (absent when it reports none). */
export type PlanRow = {key:string; provider:string; state:PlanState; link:string|null; models:string[]; plan?:string}
/** here: the caller is on the machine the server runs on, the only place Log in works. */
export type PlanRows = {here:boolean; plans:PlanRow[]; /** Log in to a sign-in for apps: where the browser goes next */ go?:string}
/** Why a key or a call did not work, in one word the screen turns into a plain sentence. */
export type KeyProblem = 'wrong_key'|'no_credit'|'busy'|'no_model'|'down'|'unreachable'|'unknown_key'|'not_a_key'|'other'
export type LlmTest = {ok:boolean; model:string; latency_ms:number; error?:string; provider?:string; reason?:KeyProblem}
/** A pasted key: whose it is (by its shape, or by asking), what it can use, the model to start on. Never the key. */
export type KeyAnswer = {provider:string|null; how:'shape'|'tried'|'stored'|null; problem:KeyProblem|null; listed:boolean;
  models:{id:string; name?:string}[]; choices:string[]; recommended:string}
/** Where it runs (backend/reach.py): `open_at`, the address other devices open (null: this
 *  computer only); whether this person, here, may change it; `address`, where links go. */
export type Reach = { place: 'computer' | 'network' | 'server'; open_at: string | null; can_change: boolean; address: string }
export type SystemFacts = {database:{host:string; port:number; name:string; local:boolean; ssl:string|null};
  data:{root:string; path:string; bytes:number; files:number; capped:boolean}; bind_host:string; private:boolean;
  app_env:'dev'|'test'|'local'|'prod'; public_url:string; workspace_roots:number;
  worker:{inline:boolean; alive:boolean; last_run_at:string|null; last_tick_at:string|null};
  versions:{app:string; commit:string; python:string; postgres:string}}
export type ChannelInfo = {key:string; name:string; enabled:boolean; configured:boolean; detail?:string|null}

// ── stored files (GET /api/files; read-only screen) ──
export type FileOrigin = 'dropped'|'linked'|'produced'|'seeded'
export type StoredFile = {artifact_id:string; name:string; path:string; folder:string; area:string; kind:FileKind; mime:string|null;
  bytes:number|null; sha256:string|null; origin:FileOrigin|null; task_id:string|null; task_ref:string|null;
  derived_from:string|null; derived_from_name:string|null; derived_from_path:string|null; created_at:string|null; modified_at?:string|null; url:string
  /** a linked folder's file that left the person's folder (kept here) */
  gone?:boolean}
// linked folders: a folder on another computer kept in step by a small client running there,
// or (kind 'git') a repository the host pulls itself by its address
export type FolderLinkState = 'in_step'|'catching_up'|'away'|'new'|'failed'
export type FolderLink = {id:string; name:string; kind?:'folder'|'git'; address?:string|null; project_id:string|null; project_name:string|null; device:string;
  state:FolderLinkState; last_seen_at:string|null; in_step_at:string|null; files:number; bytes:number; results:number;
  /** files past the folder's limit that did not come in (the most relevant did) */ left_out?:number
  /** a repository's last pull that did not work, in plain words */ failure?:string|null
  created_at:string|null; can_unlink:boolean}
/** can_pull: this person may add a repository the host pulls (the owner, git on the server) */
export type FolderLinks = {links:FolderLink[]; host:string; can_pull?:boolean}
/** found 0: nothing in it was an address. added: the ids that are new. */
export type FoundRepos = {found:number; links:FolderLink[]; added:string[]; refused:{name:string; said:string}[]}
/** area 'brought': the inbox's files brought in one folder (group; '' = brought alone) */
export type FileFolder = {area:string; prefix:string; files:number; bytes:number; group?:string}
export type FileTreeNode = {folder:string; name:string; kind:'project'|'inbox'|'unfiled'; project_id:string|null; prefix:string;
  files:number; bytes:number; children:FileFolder[]}
export type FileSort = 'name'|'kind'|'size'|'date'
export type StoredFiles = {tree:FileTreeNode[]; total_files:number; total_bytes:number; files:StoredFile[]; total:number; offset:number}

// connect: your own agent (named access keys), another person or device (join links)
export type AccessKey = { id: string; name: string; scope: 'read' | 'read_write'; created_at: string; last_used_at: string | null }
export type HereWorkspace = { id: string; name: string; person: string }
export type AuthMode = { local_owner: boolean; this_machine: boolean; mail: boolean; can_place?: boolean; workspaces?: HereWorkspace[] }
export type JoinInfo = { kind: 'invite' | 'device'; workspace: string; name: string | null; needs_email: boolean }
/** Another device asking to come in: what it is, and the mark both screens draw (0–215). */
export type DeviceKind = 'phone' | 'tablet' | 'computer'
/** `app`: a computer asking for the app through this person's link (`label`: what it is). */
export type DeviceAsk = { id: string; mark: number; kind: DeviceKind; app?: AppBuildKind; label?: string }
/** seen: a signed-in screen is showing it. */
export type AskState =
  | ({ state: 'asking'; seen: boolean } & DeviceAsk)
  | { state: 'accepted' | 'no_answer' | 'turned_away' | 'none' }
/** An ask this person just accepted: `in` once the device has taken its sign-in. */
export type AnsweredAsk = DeviceAsk & { stage: 'accepted' | 'in' }

// the desktop app: a build for a kind of computer, and the computers a person has it on
export type AppBuildKind = 'mac' | 'windows' | 'linux'
export type AppBuild = { kind: AppBuildKind; label: string; bytes: number; version: string }
/** `mine`: the kind of computer this browser is on ('' for a phone or a tablet). */
export type AppBuilds = { builds: AppBuild[]; mine: AppBuildKind | '' }
/** `this`: the computer this page is on. */
export type AppDevice = { id: string; name: string; kind: AppBuildKind | null; label: string; this: boolean; since: string }
/** A link from "Another device": opened on another computer (`/get#code`), it brings that
 *  computer in as you (`me`) or a new person (`someone`), once, with no step here. */
export type AppLink = { id: string; code: string; path: string; link: string; expires_at: string; for_whom: 'me' | 'someone' }
/** A link of yours, used: who (`name`, a person it brought in) and what it got (an app, or a
 *  browser signed in: `label` is then phone | tablet | computer). */
export type Joined = { id: string; for_whom: 'me' | 'someone'; name: string | null; got: string; label: string; app: boolean }
/** Where this browser's use of a link stands (the link page). */
export type GetState = { state: 'taken' | 'downloaded'; got: AppBuildKind } | { state: 'none' }
/** What a link opens: `taken` is this browser's own use of it, if any. */
export type GetInfo = { workspace: string; for_whom: 'me' | 'someone'; builds: Omit<AppBuild, 'version'>[]; mine: AppBuildKind | ''; taken: GetState | null }

// plug in tools: servers a workspace linked, and what each tool may do without asking
export type LinkedTool = {
  id: string; name: string; description: string; read_only: boolean; changed: boolean
  /** reads = read-only, runs · asks = stops for you each run · proposed = asks; letting it run is proposed ·
   *  free = you confirmed it may run · look = new or changed since you last looked (asks) */
  state: 'reads' | 'asks' | 'proposed' | 'free' | 'look'
}
export type LinkedServer = {
  id: string; name: string; slug: string; url: string; has_key: boolean
  status: 'ok' | 'error'; last_error: string | null; last_checked_at: string | null; tools: LinkedTool[]
}
export type LinkedServers = { servers: LinkedServer[]; local_allowed: boolean }

// skills learned from a person's own sessions (backend/engine/learn.py): tried again by the agent, decided by the person
export type LearnVerdict = 'match' | 'close' | 'miss' | 'broken'
export type LearnStatus = 'working' | 'waiting' | 'accepted' | 'dropped' | 'cannot' | 'stopped'
export type LearnSource = { session_id: string | null; title: string; machine: string; project: string; started_at: string | null }
export type LearnStep = { do: string; see?: string; else?: string }
export type LearnPair = { choice?: string; trap?: string; why?: string }
export type LearnUse = { task_id: string; ref: string; title: string; at: string | null }
/** One being learned or waiting for you. `tries`: how the shown version's tries came out. */
export type LearnItem = {
  id: string; name: string; status: LearnStatus; kind: 'text' | 'repo'; doing: string; working: boolean
  version: number | null; current: number | null; tries: (LearnVerdict | null)[]; line: string; source: LearnSource; updated_at: string | null
}
/** A skill in use, as a card. `tried`: every try of it came out the same as yours. */
export type LearnSkill = {
  id: string; name: string; use_when: string; goal: string; done: string[]; steps: LearnStep[]; decisions: LearnPair[]; dont: LearnPair[]
  text: string; version: number | null; made_by: 'model' | 'person' | null; tried: boolean; source: LearnSource; used: LearnUse[]; accepted_at: string | null
}
export type LearnOverview = { items: LearnItem[]; skills: LearnSkill[]; dropped: { id: string; name: string; updated_at: string | null }[]; working: boolean }
export type LearnSuggestion = { session_id: string; title: string; machine: string; project: string; started_at: string | null; kind: 'text' | 'repo'; corrected: number }
export type LearnCriterion = { id: string; text: string; check?: { has?: string; lacks?: string; opens?: string } }
export type LearnTry = {
  id: string; k: number; output: string; verdict: LearnVerdict | null; checks: { id: string; pass: boolean; why?: string }[]
  divergence: string; note: string; asked?: string | null; used?: string | null; problems?: string | null; applies?: boolean | null; checked?: string | null
}
export type LearnVersion = { id: string; n: number; made_by: 'model' | 'person'; change: string; instruction: string | null; worse: boolean; text: string; basis_id: string | null; created_at: string | null }
export type LearnDetail = {
  id: string; name: string; use_when: string; status: LearnStatus; kind: 'text' | 'repo'; reason: string; doing: string; working: boolean; round: number
  source: LearnSource; opener: string; result: string; criteria: LearnCriterion[]; versions: LearnVersion[]; tries: Record<string, LearnTry[]>
  shown_version_id: string | null; accepted_version_id: string | null; current_version_id: string | null
  track: { kind: string; summary: string; at: string | null; version_id: string | null }[]; used: LearnUse[]; proposal_id: string | null; line: string
  can: { decide: boolean; unaccept: boolean; restore: boolean; resume: boolean; drop: boolean; edit: boolean }
}
