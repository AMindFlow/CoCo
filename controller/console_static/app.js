/* CoCo · Resource & Delivery Workbench console.
 * Runs under a strict CSP: no inline code, no eval, no element style mutation, no HTML string injection.
 * Live mode talks to the loopback console bridge; ?demo=1 renders a self-contained offline preview.
 */
'use strict';

(() => {
  const params = new URLSearchParams(location.search);
  const DEMO = params.get('demo') === '1';
  const WAIT_SECONDS = 25;
  const $ = (id) => document.getElementById(id);

  // ---------------------------------------------------------------- DOM helpers
  function append(el, kids) {
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
  }
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === undefined || value === null || value === false) continue;
        if (key === 'class') el.className = value;
        else if (key === 'text') el.textContent = value;
        else if (key === 'checked') el.checked = Boolean(value);
        else if (key === 'selected') el.selected = Boolean(value);
        else el.setAttribute(key, value === true ? '' : String(value));
      }
    }
    append(el, kids);
    return el;
  }
  function fill(el, ...kids) { el.replaceChildren(); append(el, kids); }
  const cls = (...names) => names.filter(Boolean).join(' ');
  function bump(el) {
    el.classList.remove('is-bumped');
    void el.offsetWidth;
    el.classList.add('is-bumped');
  }
  function setText(el, text) {
    const next = String(text);
    if (el.textContent !== next) { el.textContent = next; return true; }
    return false;
  }

  // ---------------------------------------------------------------- value helpers
  const pick = (...values) => {
    for (const v of values) if (v !== undefined && v !== null && v !== '') return v;
    return undefined;
  };
  const asInt = (v) => {
    if (typeof v === 'number' && Number.isFinite(v)) return v;
    if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v);
    return undefined;
  };
  const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  function listify(x, key) {
    if (!x) return [];
    if (Array.isArray(x)) return x.map((v) => (isObj(v) ? v : { [key]: v }));
    if (isObj(x)) return Object.entries(x).map(([k, v]) => (isObj(v) ? { [key]: k, ...v } : { [key]: k, value: v }));
    return [];
  }
  function shortRev(r) {
    if (r === undefined || r === null || r === '') return '—';
    const s = String(r);
    if (/^\d+$/.test(s)) return 'r' + s;
    const tail = s.includes(':') ? s.split(':').pop() : s;
    return tail.length > 12 ? tail.slice(0, 10) : tail;
  }
  const shortSha = (s) => (s ? String(s).slice(0, 12) : '—');
  function ago(iso) {
    if (!iso) return '';
    const t = Date.parse(iso);
    if (!Number.isFinite(t)) return String(iso);
    const s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (s < 60) return s + ' 秒前';
    if (s < 3600) return Math.round(s / 60) + ' 分钟前';
    if (s < 86400) return Math.round(s / 3600) + ' 小时前';
    return Math.round(s / 86400) + ' 天前';
  }
  function newId(prefix) {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    return prefix + '-' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  const isUnknown = (v) => v === undefined || v === null || v === '' || String(v).toLowerCase() === 'unknown';
  function showValue(v) {
    if (v === undefined) return '—';
    if (v === null) return 'null';
    return typeof v === 'string' ? v : JSON.stringify(v);
  }

  // ---------------------------------------------------------------- vocabularies
  const GAP_LABELS = {
    DRAFT_ORACLE_UNREVIEWED: 'Oracle 草案尚未审阅',
    TASK_AWAITING_VERIFICATION: '输出等待独立验证',
    LOCAL_VERIFIED_REMOTE_PENDING: '本地已验证 · 远端目标待交付',
    TASK_BLOCKED: '任务受阻',
    ATTEMPT_SUSPECT: '执行状态可疑，待对账',
    OUTBOX_OPERATION_UNKNOWN: '外部操作结果未知',
    CROSS_REVIEW_PENDING: '异家交叉审查未覆盖',
  };
  const DECISION_LABELS = {
    BASELINE_CONFIRMATION_REQUIRED: ['确认项目基线', '基线确认前不会提交计划或启动受管 Worker。'],
    ORACLE_LEADER_REVIEW_REQUIRED: ['审阅 Oracle 草案', '接受后它才成为 Develop 的验收合同。'],
    CANDIDATE_HUMAN_ACCEPTANCE_REQUIRED: ['验收冻结候选', '技术完成不等于人工验收；只有项目负责人可标记 verified。'],
    RELEASE_APPROVAL_REQUIRED: ['批准发布', '发布须绑定真实授权与字节一致的候选。'],
    SUSPECT_OPERATOR_RECONCILIATION_REQUIRED: ['对账可疑执行', '需操作员只读确认真实状态，不会自动重试。'],
    UNKNOWN_REMOTE_RECONCILIATION_REQUIRED: ['对账未知远端操作', '结果未知的外部操作须先只读核对，不会自动重放。'],
  };
  // project.brief.next_actions codes -> short guidance shown under the server-provided summary + command.
  const NEXT_ACTION_NOTES = {
    CONFIRM_BASELINE: '基线确认前不会提交计划或启动受管 Worker。',
    COMMIT_PLAN: '先提交 Test 与 Develop 任务，Oracle 验收依据由 Test 分析任务产出。',
    START_RUN: '启动后就绪任务才会进入派发队列。',
    REGISTER_ORACLE: 'Test 分析任务的产出已就绪，但当前规格尚无 Oracle：先登记 Oracle 草案，经 Leader 审阅冻结后才会派发 Develop。expected_revision 须与当前 task_revision 一致。',
    REVIEW_ORACLE: '接受后它才成为 Develop 的验收合同；请将 review_ref 替换为真实的审阅对象引用。',
    COMPLETE_ORACLE_TASK: 'Oracle 已冻结，但产出它的 Test 分析任务仍停在 OUTPUT_READY。执行 task.complete 收尾即可：命令已带真实的 task_id、expected_revision 与 review_ref，无需替换占位符；收尾后该任务记为 DONE，不会重新派发。',
    DISPATCH_TASK: '请将 config_groups 替换为可用资源组；也可在“资源”页先做零占额路由预演。',
    VERIFY_LOCAL: '在独立 Test 产出上验证 Develop 产出；失败会留下用例与命令摘要。',
    RETRY_FAILED_VERIFICATION: '该 Develop attempt 已有 FAILED 的本地验证回执：重复 verification.local 只会复现失败。先以 task.retry 重新派发 Develop，产出就绪后再验证。',
    RESOLVE_BLOCKED_TASK: '先只读查看受阻原因，再决定 task.retry 或 subagent.next_fallback。',
    RETRY_BLOCKED_TASK: '该任务已受阻（BLOCKED），或 Worker 结束时没有留下经校验的 Git 产出（如 RESULT_INVALID: no_git_output）。执行 task.retry 会把它重置为 READY，在同一 worktree 上重新进入受管派发；控制台不会自动重试，执行前可先只读查看受阻原因。',
    RECONCILE_SUSPECT: '需操作员只读确认真实状态与隔离，不会自动重试。',
    RECONCILE_UNKNOWN_REMOTE: '结果未知的外部操作须先只读核对，不会自动重放。',
    EVALUATE_VISUAL_REVIEW: '独立审美复核槽位已就绪：review.evaluate_visual 经受管只读通道，把持久化截图、冻结的设计基线与 ui_probe 客观指标派发给 visual_review 候选（默认异家优先），不注入 Develop 对话、代码 diff 或测试源码。审阅须返回严格双轴 JSON，PASS 要求人体工学与视觉审美同时通过；回执绑定作者与审阅模型家族溯源。',
    RECORD_VISUAL_REVIEW: '未配置或暂无可用的独立审美复核槽位，已降级为 Leader 手工复核：先用 verification.screenshots 查看当前验证截图，再以 review.record_visual 记录 PASS 或 NEEDS_POLISH（可附 reviewer_model、reviewer_harness、reviewer_effort 溯源）。手工记录标记为 leader_manual；若项目策略要求独立复核，则不能据此冻结候选。',
  };
  // Machine availability / exclusion codes -> readable Chinese reason + actionable hint.
  const REASONS = {
    NO_POSITIVE_SIGNAL: { label: '尚无正向可用信号', tone: 'warn', hint: '宿主尚未被本机真实探活确认。请在 authority 范围运行 resources.bootstrap_local，或用 harness.observe 记录宿主观测。' },
    MISSING_HARNESS_OBSERVATION: { label: '缺少宿主观测', tone: 'warn', hint: '没有该宿主的探活记录。请在 authority 范围运行 resources.bootstrap_local 或 harness.observe。' },
    POSITIVE_SIGNAL_EXPIRED: { label: '可用信号已过期', tone: 'warn', hint: '上次的正向观测已超出有效期。重新运行 resources.bootstrap_local 刷新宿主探活。' },
    UNKNOWN: { label: '可用性未知', tone: 'warn', hint: '没有可信读数，不做推算。先完成本机宿主探活。' },
    DISABLED: { label: '条目已停用', tone: 'alert', hint: '该模型档位在配置中被停用。在“模型档位”中启用，经差异预览后原子应用。' },
    OPTION_DISABLED: { label: '条目已停用', tone: 'alert', hint: '该模型档位在配置中被停用。在“模型档位”中启用，经差异预览后原子应用。' },
    GROUP_DISABLED: { label: '资源组已停用', tone: 'alert', hint: '所属资源组已停用，组内全部条目都被排除。在“原子配置编辑”中启用该组。' },
    HOST_CAPACITY_FULL: { label: '宿主并发已满', tone: 'warn', hint: '受管名额已被占满。等待在飞执行结束，或调高 maxConcurrent、调低 hostReserve。' },
    UNAVAILABLE: { label: '当前不可用', tone: 'alert', hint: '最近一次观测判定不可用。确认宿主 CLI 已安装并登录后重新探活。' },
    COOLDOWN: { label: '失败退避中', tone: 'warn', hint: '近期执行失败后进入冷却，到期后自动恢复参与筛选。' },
    ROLE_MISMATCH: { label: '角色不匹配', tone: 'warn', hint: '该档位未登记此执行角色。换用其它角色或在配置 pool 中登记。' },
    TASK_CONSTRAINT: { label: '不满足任务约束', tone: 'warn', hint: '任务限定了模型、推理档或宿主，此档位不在允许范围内。' },
    NO_CAPACITY: { label: '无可准入名额', tone: 'warn', hint: '资源组暂无空余名额，真实派发会排队等待。' },
    CAPACITY_EXHAUSTED: { label: '名额已满', tone: 'warn', hint: '资源组暂无空余名额，真实派发会排队等待。' },
    QUOTA_UNKNOWN: { label: '额度未知', tone: 'warn', hint: '没有实测额度来源，不做推算。' },
    QUOTA_EXHAUSTED: { label: '额度耗尽', tone: 'alert', hint: '订阅或 API 额度已用尽，等待窗口重置或停用该组。' },
    OBSERVATION_STALE: { label: '观测已陈旧', tone: 'warn', hint: '观测超出新鲜度窗口，请重新探活。' },
    STALE_OBSERVATION: { label: '观测已陈旧', tone: 'warn', hint: '观测超出新鲜度窗口，请重新探活。' },
    OBSERVATION_MISSING: { label: '尚无观测', tone: 'warn', hint: '请在 authority 范围运行 resources.bootstrap_local。' },
    NOT_OBSERVED: { label: '尚未观测', tone: 'warn', hint: '请在 authority 范围运行 resources.bootstrap_local。' },
    PROBE_FAILED: { label: '探测失败', tone: 'alert', hint: '宿主 CLI 探活失败，确认已安装且可执行后重试。' },
    EXPECTED_UNAVAILABLE: { label: '预期不可用', tone: 'alert', hint: '' },
    RESOURCE_UNAVAILABLE: { label: '资源不可用', tone: 'alert', hint: '' },
    EXPECTED_AVAILABLE: { label: '预期可用', tone: 'ok', hint: '' },
    HOST_EXPOSED: { label: '宿主已探活暴露', tone: 'ok', hint: '' },
    CREDENTIAL_PRESENT: { label: '凭据已就位', tone: 'ok', hint: '' },
  };
  const SIGNAL_REASONS = new Set(['NO_POSITIVE_SIGNAL', 'MISSING_HARNESS_OBSERVATION', 'POSITIVE_SIGNAL_EXPIRED', 'UNKNOWN', 'OBSERVATION_MISSING', 'NOT_OBSERVED']);
  const BOOTSTRAP_COMMAND = "deliveryctl resources.bootstrap_local --payload '{\"scope_id\":\"authority\",\"request_id\":\"boot-1\"}'";
  const reasonInfo = (code) => (code ? REASONS[String(code).toUpperCase()] || null : null);
  const reasonLabel = (code) => { const info = reasonInfo(code); return info ? info.label : code; };
  const reasonTone = (code) => { const info = reasonInfo(code); return info && info.tone === 'alert' ? 'badge--alert' : info && info.tone === 'ok' ? '' : 'badge--warn'; };
  const STATE_LABELS = {
    RUNNING: '执行中', STARTING: '启动中', WAITING_INPUT: '等待输入', CANCEL_REQUESTED: '取消中',
    RESERVED: '已预留', QUEUED: '排队', SUSPECT: '可疑', LOST: '失联', SUCCEEDED: '已成功', FAILED: '失败',
    DONE: '已完成', OUTPUT_READY: '输出就绪', BLOCKED: '受阻', PENDING: '待派', READY: '就绪',
    DRAFT: '草案', PLANNED: '已计划', PAUSED: '已暂停', COMPLETE: '技术完成', CANCELLED: '已取消',
    AWAITING_HOST_LAUNCH: '待宿主拉起',
  };
  const STATE_TONE = {
    RUNNING: '', STARTING: 'warn', WAITING_INPUT: 'warn', CANCEL_REQUESTED: 'warn', RESERVED: 'outline',
    QUEUED: 'muted', SUSPECT: 'alert', LOST: 'alert', FAILED: 'alert', BLOCKED: 'alert', DRAFT: 'warn',
    OUTPUT_READY: 'bloom', PENDING: 'muted', PAUSED: 'muted',
  };
  const TIERS = [
    { key: 'local', tier: 'Tier 1', label: '本地候选' },
    { key: 'pr', tier: 'Tier 2', label: '标准 PR' },
    { key: 'release', tier: 'Tier 3', label: '强审阅发布' },
  ];
  const TIER_LABELS = { local: '本地候选', pr: '标准 PR', release: '强审阅发布' };
  const OUTCOME_LABELS = {
    completed_local: '本地完成',
    local_verified_remote_target_pending: '本地已验 · 远端待交付',
    merged: '已合并', completed_pr: 'PR 已合并', released: '已发布',
  };
  const ACTIVE_STATES = new Set(['RUNNING', 'STARTING', 'WAITING_INPUT', 'CANCEL_REQUESTED', 'RESERVED', 'SUSPECT', 'LOST']);
  // resources.infer_model_family vocabulary -> display label; anything else renders as-is under the neutral tone.
  const FAMILY_LABELS = { claude: 'Claude', gemini: 'Gemini', gpt: 'GPT', deepseek: 'DeepSeek', qwen: 'Qwen', other: '其他' };
  const ROLE_LABELS = { visual_review: 'visual_review · 独立审美复核' };
  const VISUAL_SOURCES = {
    managed_slot: { label: '独立只读槽位', hint: 'review.evaluate_visual 受管只读派发，上下文隔离' },
    leader_manual: { label: 'Leader 手工复核', hint: 'review.record_visual 手工记录（优雅降级路径）' },
  };

  const stateBadge = (s) => h('span', { class: cls('badge', STATE_TONE[s] && 'badge--' + STATE_TONE[s]) }, STATE_LABELS[s] || s || '未知');
  const unknownMark = (label = '未知') => h('em', { class: 'unknown', title: '没有可信读数，不做推算' }, label);
  const familyKey = (f) => (typeof f === 'string' && f.trim() ? f.trim().toLowerCase() : '');
  const familyLabel = (f) => { const k = familyKey(f); return k ? FAMILY_LABELS[k] || String(f) : ''; };
  // model_family badge; the tone is keyed off the known family vocabulary via a data attribute (no inline styles).
  const famBadge = (f, extra) => {
    const k = familyKey(f);
    if (!k) return null;
    return h('span', { class: cls('fam', extra), 'data-family': FAMILY_LABELS[k] ? k : 'other', title: 'model_family · ' + k }, familyLabel(k));
  };

  // ---------------------------------------------------------------- readable ids, copyable commands, guidance
  const shortId = (id) => { const s = String(id ?? ''); return s.length > 16 ? s.slice(0, 12) + '…' : s; };
  const idTag = (id, extra) => h('span', { class: cls('oid mono', extra), title: String(id ?? '') }, shortId(id));
  const optionTitle = (o) => [o.model, o.effort].filter(Boolean).join(' · ') || o.label || shortId(o.id);
  const commandText = (c) => (typeof c === 'string' ? c.trim()
    : Array.isArray(c) ? c.map((part) => (/[\s'"]/.test(String(part)) ? JSON.stringify(String(part)) : String(part))).join(' ') : '');
  function cmdBlock(command, label) {
    const text = commandText(command);
    if (!text) return null;
    return h('div', { class: 'cmd' },
      h('code', { class: 'cmd__text' }, text),
      h('button', { class: 'cmd__copy', type: 'button', 'data-copy': text, 'aria-label': label || '复制命令' }, '复制'));
  }
  function guideBlock({ tone, eyebrow, title, body, facts = [], steps = [], foot }) {
    return h('div', { class: cls('guide', tone && tone.split(' ').map((t) => 'guide--' + t).join(' ')) },
      h('div', { class: 'guide__lead' },
        eyebrow ? h('p', { class: 'guide__eyebrow' }, eyebrow) : null,
        h('p', { class: 'guide__title' }, title),
        body ? h('p', { class: 'guide__body' }, body) : null,
        facts.length ? h('ul', { class: 'guide__facts' }, facts.map((f) => h('li', { class: 'guide__fact' }, f))) : null),
      h('ol', { class: 'guide__steps' }, steps.map((s) => h('li', { class: 'guide__step' },
        h('div', { class: 'guide__text' },
          h('span', { class: 'guide__summary' }, s.summary),
          s.code ? h('span', { class: 'badge badge--outline' }, h('span', { class: 'code' }, s.code)) : null,
          s.primary ? h('span', { class: 'badge' }, '首选') : null),
        s.command ? cmdBlock(s.command, '复制命令：' + s.summary) : null,
        s.note ? h('p', { class: 'guide__note' }, s.note) : null,
        s.extra || null))),
      foot ? h('p', { class: 'guide__foot' }, foot) : null);
  }
  const bootstrapSteps = () => [
    { summary: '在 authority 范围对本机宿主做真实探活', code: 'resources.bootstrap_local', command: BOOTSTRAP_COMMAND,
      note: '只执行本地 --version 探测、零网络；仅为实测已安装的宿主写入正向观测，未安装者如实列入 unavailable_harnesses，不会伪造可用信号。' },
    { summary: '探活完成后回到本页重新预演路由', note: '若 deliveryd 使用自定义状态目录，请在 deliveryctl 后追加 --home <HOME>。' },
  ];
  async function copyText(text, source) {
    try {
      if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return 'done'; }
    } catch { /* fall back to selection copy */ }
    const selection = window.getSelection ? window.getSelection() : null;
    if (!source || !selection) return 'fail';
    const range = document.createRange();
    range.selectNodeContents(source);
    selection.removeAllRanges();
    selection.addRange(range);
    try { if (document.execCommand('copy')) return 'done'; } catch { /* keep the selection for manual copy */ }
    return 'selected';
  }
  document.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-copy]');
    if (!btn) return;
    const outcome = await copyText(btn.getAttribute('data-copy'), btn.previousElementSibling);
    btn.dataset.state = outcome;
    btn.textContent = { done: '已复制', selected: '已选中 · ⌘C', fail: '复制失败' }[outcome];
    clearTimeout(btn.copyTimer);
    btn.copyTimer = setTimeout(() => { delete btn.dataset.state; btn.textContent = '复制'; }, 2200);
  });

  // ---------------------------------------------------------------- state
  const initialHash = location.hash.replace('#', '');
  const state = {
    tab: initialHash === 'delivery' ? 'delivery' : 'resources',
    overview: null,
    brief: null,
    groups: [],
    options: [],
    projects: [],
    active: [],
    queued: [],
    cursor: null,
    projectId: params.get('project_id') || '',
    autoProjectChosen: false,
    staged: { groups: {}, options: {} },
    baseRevision: null,
    editGroup: '',
    dry: null,
    conflict: null,
    route: null,
    routeForm: { project: null, role: null, groups: null },
    events: [],
    eventKeys: new Set(),
    link: 'idle',
    loadGen: 0,
  };
  const currentRevision = () => (state.overview ? state.overview.configuration_revision : undefined);
  const groupByName = (name) => state.groups.find((g) => g.name === name);

  // ---------------------------------------------------------------- normalisers
  function normGroup(g) {
    const obs = isObj(g.observation) ? g.observation : isObj(g.observed) ? g.observed : isObj(g.quota) ? g.quota : {};
    const desired = isObj(g.desired) ? g.desired : {};
    const enabled = pick(desired.enabled, g.enabled) !== false;
    const maxConcurrent = asInt(pick(desired.maxConcurrent, g.maxConcurrent, g.max_concurrent)) ?? 0;
    const hostReserve = asInt(pick(desired.hostReserve, g.hostReserve, g.host_reserve)) ?? 0;
    const reserved = asInt(g.reserved) ?? 0;
    const confirmed = asInt(g.confirmed_active) ?? 0;
    const unknown = asInt(g.unknown_active) ?? 0;
    const queued = asInt(g.queued) ?? 0;
    const effective = asInt(g.effective_cap) ?? (enabled ? Math.max(0, maxConcurrent - hostReserve) : 0);
    const available = asInt(g.available_for_admission) ?? Math.max(0, effective - reserved - confirmed - unknown);
    return {
      name: String(pick(g.name, g.group, g.config_group, g.id, '?')),
      label: pick(g.label, g.display_name, g.description),
      enabled, maxConcurrent, hostReserve, reserved, confirmed, unknown, queued, effective, available,
      freshness: pick(g.freshness, obs.freshness, obs.state, obs.status),
      quotaSource: pick(g.quota_source, obs.quota_source, obs.source),
      remaining: pick(g.quota_remaining, g.remaining, obs.remaining, obs.quota_remaining),
      observedAt: pick(g.observed_at, obs.observed_at, obs.checked_at, obs.at),
    };
  }
  // Self-contained on purpose: resources.overview / route_preview nest model, effort and harness under `entry`.
  function normOption(o, i) {
    const plain = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
    const first = (...values) => { for (const v of values) if (v !== undefined && v !== null && v !== '') return v; return undefined; };
    const src = plain(o) ? o : {};
    const entry = plain(src.entry) ? src.entry : {};
    const inner = plain(src.option) ? src.option : {};
    const opt = { ...entry, ...inner, ...src };
    const reasons = Array.isArray(opt.reasons) ? opt.reasons.filter((r) => r !== null && r !== undefined && r !== '').map(String) : [];
    const roleList = first(opt.roles, opt.role);
    return {
      id: String(first(opt.option_id, opt.id, 'option-' + (i ?? 0))),
      group: first(opt.config_group, opt.group),
      model: first(entry.model, inner.model, opt.model, opt.model_id),
      effort: first(entry.effort, inner.effort, opt.effort, opt.reasoning_effort),
      harness: first(entry.harness, inner.harness, opt.harness, opt.host),
      modelFamily: first(opt.model_family, entry.model_family, inner.model_family),
      roles: roleList === undefined ? [] : Array.isArray(roleList) ? roleList.map(String) : [String(roleList)],
      enabled: opt.enabled !== false,
      groupEnabled: opt.group_enabled !== false,
      available: typeof opt.available === 'boolean' ? opt.available : undefined,
      label: first(opt.label, entry.label),
      availability: opt.availability,
      basis: opt.basis,
      reason: first(opt.reason, opt.exclusion_reason, reasons[0]),
      reasons,
      detail: first(opt.detail, opt.message),
    };
  }
  // The overview lists one view per (option, role) pool slot; fold them into one row per option.
  function mergeOptions(list) {
    const byId = new Map();
    for (const o of list) {
      const prev = byId.get(o.id);
      if (!prev) { byId.set(o.id, o); continue; }
      for (const r of o.roles) if (!prev.roles.includes(r)) prev.roles.push(r);
      if (o.available === true && prev.available !== true) Object.assign(prev, { available: true, availability: o.availability, basis: o.basis, reason: o.reason, reasons: o.reasons });
    }
    return Array.from(byId.values());
  }
  const isAvailable = (o) => o.available === true || (o.available === undefined && o.availability === 'EXPECTED_AVAILABLE');
  const blockReason = (o) => String(pick(o.reason, o.basis, o.availability, 'UNKNOWN'));
  function normAttempt(a) {
    const opt = isObj(a.option) ? a.option : {};
    return {
      id: pick(a.attempt_id, a.id),
      project: pick(a.project_id, a.scope_id),
      task: a.task_id,
      state: a.state,
      optionId: pick(a.option_id, opt.option_id),
      model: pick(a.model, opt.model),
      effort: pick(a.effort, opt.effort),
      harness: pick(a.harness, opt.harness),
      group: pick(a.config_group, opt.config_group),
      revision: a.configuration_revision,
      since: pick(a.started_at, a.reserved_at, a.created_at, a.updated_at),
    };
  }
  function normProject(p) {
    return { id: String(pick(p.project_id, p.id, p.scope_id, p.value, '')), name: pick(p.name, p.title), state: p.state };
  }
  function normDiff(d) {
    if (!d) return [];
    if (Array.isArray(d)) {
      return d.map((x) => (isObj(x)
        ? { path: String(pick(x.path, x.pointer, x.json_pointer, x.field, '')), op: pick(x.op, x.kind, x.change),
            before: [x.before, x.old, x.from, x.previous, x.expected].find((v) => v !== undefined),
            after: [x.after, x.new, x.to, x.value, x.actual].find((v) => v !== undefined) }
        : { path: String(x) }));
    }
    if (isObj(d)) {
      return Object.entries(d).map(([k, v]) => (isObj(v) && ('before' in v || 'after' in v || 'old' in v || 'new' in v)
        ? { path: k, before: 'before' in v ? v.before : v.old, after: 'after' in v ? v.after : v.new }
        : { path: k, after: v }));
    }
    return [{ path: String(d) }];
  }
  function cursorFor(scope) {
    const c = state.cursor;
    if (isObj(c)) return asInt(pick(c[scope], c.authority, 0)) ?? 0;
    return asInt(c) ?? 0;
  }
  function maxCursor() {
    const c = state.cursor;
    if (isObj(c)) return Math.max(0, ...Object.values(c).map((v) => asInt(v) ?? 0));
    return asInt(c);
  }

  // ---------------------------------------------------------------- API
  class ApiError extends Error {
    constructor(status, data, message) { super(message); this.status = status; this.data = data; }
  }
  async function api(method, path, body, { signal, timeoutMs = 20000 } = {}) {
    if (DEMO) return Demo.handle(method, path, body);
    const controller = new AbortController();
    const relay = () => controller.abort();
    if (signal) { if (signal.aborted) controller.abort(); else signal.addEventListener('abort', relay, { once: true }); }
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(path, {
        method,
        headers: body === undefined || body === null ? { Accept: 'application/json' } : { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: body === undefined || body === null ? undefined : JSON.stringify(body),
        credentials: 'same-origin',
        cache: 'no-store',
        redirect: 'error',
        signal: controller.signal,
      });
      const text = await response.text();
      let data = null;
      try { data = text ? JSON.parse(text) : null; } catch { data = { message: text.slice(0, 280) }; }
      if (!response.ok) throw new ApiError(response.status, data, 'HTTP ' + response.status);
      return data;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (signal && signal.aborted) { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }
      throw new ApiError(0, null, controller.signal.aborted ? '请求超时' : '无法连接本机控制台');
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener('abort', relay);
    }
  }
  // Mutating POST /api/... handlers answer the deliveryd envelope {"accepted": true, "result": {...}};
  // older daemons and the offline demo answer the flat result object. Always read the inner object.
  function unwrapResult(raw) {
    if (!isObj(raw)) return {};
    return isObj(raw.result) ? raw.result : raw;
  }
  function errData(error) {
    const d = error && error.data;
    if (!isObj(d)) return {};
    const inner = isObj(d.error) ? d.error : d;
    const details = isObj(inner.details) ? inner.details : {};
    return { ...details, ...inner };
  }
  function errText(error) {
    const d = errData(error);
    const code = d.code || (error && error.status ? 'HTTP ' + error.status : '');
    const message = d.message || (error && error.message) || '未知错误';
    return code && code !== message ? code + ' · ' + message : message;
  }

  // ---------------------------------------------------------------- connection / banner
  const LINK_TEXT = {
    idle: '正在建立本机连接', live: '实时 · 事件长轮询', retry: '连接中断 · 正在重连',
    auth: '需要本机会话授权', error: '控制台不可达', demo: '离线演示 · 无守护进程',
  };
  function setLink(kind, text) {
    state.link = kind;
    $('link-state').dataset.state = kind;
    setText($('link-text'), text || LINK_TEXT[kind]);
    const chip = $('t-cursor-state');
    chip.dataset.state = kind;
    setText(chip, { idle: '待连接', live: '已订阅', retry: '重连中', auth: '未授权', error: '离线', demo: '演示' }[kind] || kind);
  }
  let bannerAction = null;
  function showBanner({ title, body, tone = 'alert', action = '重新连接', onAction }) {
    const banner = $('banner');
    banner.dataset.tone = tone;
    setText($('banner-title'), title);
    setText($('banner-body'), body);
    const btn = $('banner-action');
    btn.textContent = action;
    btn.hidden = !onAction;
    bannerAction = onAction || null;
    banner.hidden = false;
  }
  function hideBanner() { $('banner').hidden = true; }
  $('banner-action').addEventListener('click', () => { if (bannerAction) bannerAction(); });

  function requireAuth() {
    stopLoops();
    setLink('auth');
    showBanner({
      title: '需要控制台会话授权',
      body: '此标签页尚未持有本机控制台会话，受保护的资源与交付数据不会加载。请使用 coco-console 启动时在终端打印的本机授权链接重新打开本页；也可在地址后加 ?demo=1 查看离线演示。',
      onAction: () => loadSnapshot({ restart: true }),
      action: '已授权，重新读取',
    });
  }

  // ---------------------------------------------------------------- snapshot
  let refreshTimer = 0;
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => loadSnapshot({ restart: false }), 320);
  }
  async function loadSnapshot({ restart = true } = {}) {
    const gen = ++state.loadGen;
    const query = state.projectId ? '?project_id=' + encodeURIComponent(state.projectId) : '';
    try {
      const raw = await api('GET', '/api/snapshot' + query);
      if (gen !== state.loadGen) return false;
      hideBanner();
      applySnapshot(raw, restart);
      if (!state.projectId && state.projects.length && !state.autoProjectChosen) {
        state.autoProjectChosen = true;
        state.projectId = state.projects[0].id;
        syncUrl();
        return await loadSnapshot({ restart });
      }
      if (restart || (!homePaths.data && !homePaths.loading)) loadHomePaths();
      if (DEMO) setLink('demo');
      else {
        const started = restart || !loops.size;
        if (started) startLoops();
        // The snapshot itself proves the loopback bridge is healthy: go live now instead of
        // waiting for the first long-poll round-trip. A loop already backing off keeps 'retry'.
        if (started || state.link !== 'retry') setLink('live');
      }
      return true;
    } catch (error) {
      if (gen !== state.loadGen) return false;
      if (error.status === 403) { requireAuth(); return false; }
      setLink('error', '快照读取失败');
      showBanner({
        title: '无法读取资源快照',
        body: errText(error) + '。deliveryd 与在飞 Worker 不受影响；确认 coco-console 仍在运行后重试。',
        tone: 'warn',
        onAction: () => loadSnapshot({ restart: true }),
        action: '重新读取',
      });
      return false;
    }
  }
  function applySnapshot(raw, restart) {
    const snap = isObj(raw) ? raw : {};
    const ov = isObj(snap.overview) ? snap.overview : snap;
    state.overview = ov;
    state.groups = listify(ov.groups, 'name').map(normGroup);
    state.options = mergeOptions(listify(ov.options, 'option_id').map(normOption));
    state.active = (Array.isArray(ov.active_attempts) ? ov.active_attempts : []).map(normAttempt);
    state.queued = (Array.isArray(ov.queued_attempts) ? ov.queued_attempts : []).map(normAttempt);
    state.projects = listify(ov.projects, 'project_id').map(normProject).filter((p) => p.id);
    state.brief = isObj(snap.brief) ? snap.brief : null;
    const snapCursors = isObj(snap.cursors) ? snap.cursors : null;
    const snapCursor = pick(snap.cursor, ov.latest_cursor);
    if (snapCursors) {
      const normalized = {};
      for (const [k, v] of Object.entries(snapCursors)) {
        const n = asInt(v);
        if (n !== undefined) normalized[k] = n;
      }
      if (restart || !isObj(state.cursor)) state.cursor = normalized;
      else {
        const merged = { ...state.cursor };
        for (const [k, v] of Object.entries(normalized)) merged[k] = Math.max(asInt(merged[k]) ?? 0, v);
        state.cursor = merged;
      }
    } else if (restart || state.cursor === null) {
      state.cursor = snapCursor ?? 0;
    } else if (!isObj(state.cursor) && asInt(snapCursor) !== undefined) {
      state.cursor = Math.max(asInt(state.cursor) ?? 0, asInt(snapCursor));
    }
    if (!state.editGroup || !groupByName(state.editGroup)) state.editGroup = state.groups[0] ? state.groups[0].name : '';
    ensureBase();
    renderAll();
  }

  // ---------------------------------------------------------------- live events (long-poll, zero timer polling)
  const loops = new Map();
  function stopLoops() {
    for (const loop of loops.values()) { loop.stopped = true; if (loop.ctrl) loop.ctrl.abort(); if (loop.wake) loop.wake(); }
    loops.clear();
  }
  function startLoops() {
    stopLoops();
    if (DEMO) return;
    const scopes = ['authority'];
    if (state.projectId && state.projectId !== 'authority') scopes.push(state.projectId);
    for (const scope of scopes) {
      const loop = { scope, cursor: cursorFor(scope), ctrl: null, stopped: false, backoff: 0, wake: null };
      loops.set(scope, loop);
      runLoop(loop);
    }
  }
  function napUnlessStopped(loop, ms) {
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, ms);
      loop.wake = () => { clearTimeout(timer); resolve(); };
    });
  }
  async function runLoop(loop) {
    while (!loop.stopped) {
      loop.ctrl = new AbortController();
      const query = new URLSearchParams({ scope_id: loop.scope, after_cursor: String(loop.cursor), timeout_seconds: String(WAIT_SECONDS) });
      try {
        const result = await api('GET', '/api/events/wait?' + query.toString(), null, { signal: loop.ctrl.signal, timeoutMs: (WAIT_SECONDS + 10) * 1000 });
        if (loop.stopped) return;
        loop.backoff = 0;
        if (state.link !== 'live') { setLink('live'); hideBanner(); }
        const payload = Array.isArray(result) ? { events: result } : (isObj(result) ? result : {});
        if (payload.stopped === true) {
          stopLoops();
          setLink('error', '守护进程已停止');
          return;
        }
        const events = Array.isArray(payload.events) ? payload.events : Array.isArray(payload.items) ? payload.items : [];
        if (payload.gap_detected === true) {
          pushEvents([{ seq: pick(payload.latest_cursor, payload.cursor), kind: 'gap_detected · 重取快照', scope_id: loop.scope }]);
          loadSnapshot({ restart: true });
          return;
        }
        const seqs = events.map((e) => asInt(e && e.seq)).filter((n) => n !== undefined);
        const next = Math.max(loop.cursor, ...seqs, asInt(pick(payload.next_cursor, payload.cursor)) ?? 0);
        loop.cursor = next;
        advanceCursor(loop.scope, next);
        if (events.length) { pushEvents(events, loop.scope); scheduleRefresh(); }
      } catch (error) {
        if (loop.stopped || error.name === 'AbortError') return;
        if (error.status === 403) { requireAuth(); return; }
        loop.backoff = Math.min(30000, loop.backoff ? loop.backoff * 2 : 1500);
        setLink('retry', '连接中断 · ' + Math.round(loop.backoff / 1000) + ' 秒后重连');
        await napUnlessStopped(loop, loop.backoff);
      }
    }
  }
  function advanceCursor(scope, value) {
    if (isObj(state.cursor)) state.cursor = { ...state.cursor, [scope]: Math.max(asInt(state.cursor[scope]) ?? 0, value) };
    else state.cursor = Math.max(asInt(state.cursor) ?? 0, value);
    renderCursor();
  }
  function pushEvents(events, scope) {
    let added = 0;
    for (const e of events) {
      if (!e) continue;
      const key = (e.seq ?? '') + '|' + (e.kind ?? '') + '|' + (e.scope_id ?? scope ?? '');
      if (state.eventKeys.has(key)) continue;
      state.eventKeys.add(key);
      state.events.unshift({ seq: e.seq, kind: pick(e.kind, e.type, 'event'), scope: pick(e.scope_id, scope), at: pick(e.at, e.created_at, e.recorded_at), fresh: true });
      added += 1;
    }
    if (state.events.length > 40) state.events.length = 40;
    if (added) renderEvents();
  }

  // ---------------------------------------------------------------- staging & editor
  const hasStaged = () => Object.keys(state.staged.groups).length > 0 || Object.keys(state.staged.options).length > 0;
  function ensureBase() { if (!hasStaged() || state.baseRevision === null) state.baseRevision = currentRevision() ?? null; }
  function buildChanges() {
    const changes = {};
    if (Object.keys(state.staged.groups).length) changes.groups = JSON.parse(JSON.stringify(state.staged.groups));
    if (Object.keys(state.staged.options).length) changes.options = JSON.parse(JSON.stringify(state.staged.options));
    return changes;
  }
  const fingerprint = () => JSON.stringify({ c: buildChanges(), b: state.baseRevision });
  function stagedGroupValue(g, key) {
    const st = state.staged.groups[g.name];
    return st && key in st ? st[key] : g[key];
  }
  function validateStaged() {
    for (const [name, st] of Object.entries(state.staged.groups)) {
      const g = groupByName(name);
      if (!g) return '资源组 ' + name + ' 已不存在，请清除暂存。';
      const max = 'maxConcurrent' in st ? st.maxConcurrent : g.maxConcurrent;
      const reserve = 'hostReserve' in st ? st.hostReserve : g.hostReserve;
      if (!Number.isInteger(max) || max < 0) return name + '：并发上限须为非负整数。';
      if (!Number.isInteger(reserve) || reserve < 0) return name + '：宿主预留须为非负整数。';
      if (reserve > max) return name + '：宿主预留不能超过并发上限（0 ≤ hostReserve ≤ maxConcurrent）。';
    }
    return '';
  }
  function invalidateDry() {
    state.dry = null;
    $('ed-diff').hidden = true;
  }
  function stageFromEditor() {
    const g = groupByName(state.editGroup);
    if (!g) return;
    const next = {};
    const enabled = $('ed-enabled').checked;
    if (enabled !== g.enabled) next.enabled = enabled;
    for (const [id, key] of [['ed-max', 'maxConcurrent'], ['ed-reserve', 'hostReserve']]) {
      const rawValue = $(id).value.trim();
      const value = rawValue === '' ? null : Number(rawValue);
      if (value !== g[key]) next[key] = value;
    }
    if (Object.keys(next).length) state.staged.groups[g.name] = next;
    else delete state.staged.groups[g.name];
    afterStageChange();
  }
  function afterStageChange() {
    invalidateDry();
    setEdStatus('');
    ensureBase();
    renderPool();
    renderProfiles();
    renderEditorMeta();
  }
  function rebaseStaged() {
    for (const [name, st] of Object.entries(state.staged.groups)) {
      const g = groupByName(name);
      if (!g) { delete state.staged.groups[name]; continue; }
      for (const key of Object.keys(st)) if (st[key] === g[key]) delete st[key];
      if (!Object.keys(st).length) delete state.staged.groups[name];
    }
    for (const [id, st] of Object.entries(state.staged.options)) {
      const o = state.options.find((x) => x.id === id);
      if (!o || o.enabled === st.enabled) delete state.staged.options[id];
    }
    state.baseRevision = currentRevision() ?? null;
  }
  function setEdStatus(text, tone) {
    const el = $('ed-status');
    el.textContent = text;
    if (tone) el.dataset.tone = tone; else delete el.dataset.tone;
  }
  function busy(btn, on) { btn.classList.toggle('is-busy', on); btn.disabled = on; btn.setAttribute('aria-busy', String(on)); }

  async function runDryRun() {
    const err = validateStaged();
    if (err) { setEdStatus(err, 'error'); return; }
    if (!hasStaged()) { setEdStatus('没有暂存的修改：调整资源组或模型档位后再预览差异。', 'warn'); return; }
    const btn = $('ed-dryrun');
    busy(btn, true);
    setEdStatus('正在计算差异（不写盘）…');
    const fp = fingerprint();
    try {
      const result = await api('POST', '/api/resources/update', {
        scope_id: 'authority', expected_configuration_revision: state.baseRevision,
        changes: buildChanges(), dry_run: true,
      });
      state.conflict = null;
      $('cf-panel').hidden = true;
      state.dry = { fp, result: unwrapResult(result) };
      renderDiffPanel();
      setEdStatus('差异已生成，零落盘。确认无误后可原子应用。');
    } catch (error) {
      handleUpdateError(error);
    } finally {
      busy(btn, false);
      renderEditorMeta();
    }
  }
  async function runApply() {
    if (!state.dry || state.dry.fp !== fingerprint()) { setEdStatus('暂存内容已变化，请先重新预览差异。', 'warn'); return; }
    const btn = $('ed-apply');
    busy(btn, true);
    setEdStatus('正在原子写入 orchestrator.json…');
    try {
      const result = await api('POST', '/api/resources/update', {
        scope_id: 'authority', request_id: newId('console-apply'),
        expected_configuration_revision: state.baseRevision,
        changes: buildChanges(), dry_run: false,
      });
      const r = unwrapResult(result);
      state.staged = { groups: {}, options: {} };
      state.baseRevision = null;
      invalidateDry();
      const newRev = pick(r.configuration_revision, r.target_configuration_revision);
      setEdStatus('已原子应用 · 新修订 ' + shortRev(newRev) + (r.backup_ref ? ' · 备份 ' + r.backup_ref : '') + '。在飞执行保持原冻结修订。');
      await loadSnapshot({ restart: false });
    } catch (error) {
      handleUpdateError(error);
    } finally {
      btn.classList.remove('is-busy');
      btn.removeAttribute('aria-busy');
      renderEditorMeta();
    }
  }
  function handleUpdateError(error) {
    if (error.status === 403) { requireAuth(); setEdStatus('需要本机会话授权后才能修改配置。', 'error'); return; }
    const d = errData(error);
    if (error.status === 409 || d.code === 'RESOURCE_CONFIG_CONFLICT') {
      invalidateDry();
      state.conflict = d;
      renderConflict();
      setEdStatus('写入被拒绝：配置修订已变化，未落盘。', 'error');
      return;
    }
    setEdError(error);
  }
  // Render server-provided guidance (hint / next_step / command …) instead of a bare error code.
  function setEdError(error) {
    const d = errData(error);
    const el = $('ed-status');
    el.dataset.tone = 'error';
    const hints = [];
    const commands = [];
    const addHint = (v) => { if (typeof v === 'string' && v.trim() && !hints.includes(v.trim())) hints.push(v.trim()); };
    const addCommand = (v) => { const t = commandText(v); if (t && !commands.includes(t)) commands.push(t); };
    for (const key of ['hint', 'next_step', 'guidance', 'remediation']) {
      const v = d[key];
      if (isObj(v)) { addHint(pick(v.summary, v.message, v.hint)); addCommand(v.command); } else addHint(v);
    }
    for (const key of ['command', 'init_command', 'suggested_command']) addCommand(d[key]);
    const path = [d.path, d.source_path, d.resource_source, d.source].find((v) => typeof v === 'string' && /[\\/]/.test(v));
    fill(el, h('div', { class: 'ed-error' },
      h('p', { class: 'ed-error__head' },
        d.code || error.status ? h('span', { class: 'code' }, d.code || 'HTTP ' + error.status) : null,
        h('span', null, d.message || error.message || '未知错误')),
      path ? h('p', { class: 'ed-error__path' }, '配置文件 ', h('span', { class: 'mono' }, path)) : null,
      hints.map((t) => h('p', { class: 'ed-error__hint' }, t)),
      commands.map((c) => cmdBlock(c, '复制修复命令'))));
  }

  // ---------------------------------------------------------------- route preview & dispatch
  async function runRoutePreview(event) {
    event.preventDefault();
    const project = $('rp-project').value;
    const role = $('rp-role').value;
    const groups = Array.from($('rp-groups').querySelectorAll('input[type="checkbox"]:checked')).map((i) => i.value);
    const task = $('rp-task').value.trim();
    const status = $('rp-status');
    delete status.dataset.tone;
    if (!project) { status.dataset.tone = 'error'; status.textContent = '请选择项目。'; return; }
    if (!groups.length) { status.dataset.tone = 'error'; status.textContent = '至少选择一个资源组。'; return; }
    const body = { project_id: project, role, config_groups: groups };
    if (task) body.task_id = task;
    const btn = $('rp-submit');
    busy(btn, true);
    status.textContent = '正在预演（零占额）…';
    try {
      const result = await api('POST', '/api/route-preview', body);
      const inner = unwrapResult(result);
      const r = isObj(inner.route_preview) ? inner.route_preview : inner;
      state.route = { request: body, result: r };
      status.textContent = '预演完成 · 未预留任何名额。';
      renderRoute();
    } catch (error) {
      if (error.status === 403) requireAuth();
      status.dataset.tone = 'error';
      status.textContent = errText(error);
    } finally {
      busy(btn, false);
    }
  }
  async function runDispatch() {
    const status = $('dp-status');
    delete status.dataset.tone;
    if (!state.route) return;
    if (state.route.request && state.route.request.role === 'visual_review') {
      status.dataset.tone = 'error';
      status.textContent = 'visual_review 为只读审美复核槽位，请通过 review.evaluate_visual 触发。';
      return;
    }
    const task = $('rp-task').value.trim();
    if (!task) { status.dataset.tone = 'error'; status.textContent = '派发需要任务 ID：在上方填写后重新预演。'; return; }
    if (!$('dp-confirm').checked) { status.dataset.tone = 'error'; status.textContent = '请先确认操作员授权。'; return; }
    const req = state.route.request;
    const body = { project_id: req.project_id, task_id: task, role: req.role, config_groups: req.config_groups, request_id: newId('console-dispatch') };
    const briefProject = isObj(state.brief) && isObj(state.brief.project_summary)
      ? state.brief.project_summary.project_id
      : null;
    if (briefProject && briefProject === req.project_id && Array.isArray(state.brief.tasks)) {
      const matched = state.brief.tasks.find((t) => t && t.task_id === task);
      if (matched && Number.isInteger(matched.task_revision)) body.expected_revision = matched.task_revision;
    }
    const option = $('dp-option').value;
    if (option) body.option_id = option;
    const btn = $('dp-submit');
    busy(btn, true);
    status.textContent = '正在原子预留名额并派发…';
    try {
      const result = await api('POST', '/api/dispatch', body);
      const r = unwrapResult(result);
      const dState = r.dispatch_state || (isObj(r.attempt) ? r.attempt.state : undefined) || r.state;
      const actionNote = isObj(r.host_action)
        ? ' · 下一步：宿主执行 ' + (r.host_action.begin_command || 'subagent.begin')
          + (r.host_action.context_ref ? ' (' + r.host_action.context_ref + ')' : '')
        : '';
      status.textContent = '已提交 · ' + (r.attempt_id ? 'attempt ' + r.attempt_id + ' · ' : '')
        + (STATE_LABELS[dState] || dState || '已受理') + actionNote;
      $('dp-confirm').checked = false;
      scheduleRefresh();
    } catch (error) {
      if (error.status === 403) requireAuth();
      status.dataset.tone = 'error';
      status.textContent = errText(error);
    } finally {
      btn.classList.remove('is-busy');
      btn.removeAttribute('aria-busy');
      syncDispatchButton();
    }
  }
  function syncDispatchButton() { $('dp-submit').disabled = !$('dp-confirm').checked; }

  // ---------------------------------------------------------------- render: resources
  function renderAll() {
    renderMode();
    renderTelemetry();
    renderPool();
    renderProfiles();
    renderResourceGuide();
    renderRouteForm();
    renderEditor();
    renderAttempts();
    renderEvents();
    renderProjects();
    renderBrief();
  }
  function renderMode() {
    const tag = $('mode-tag');
    tag.dataset.mode = DEMO ? 'demo' : 'live';
    setText(tag, DEMO ? '离线演示 · 合成数据' : '实时 · 本机回环');
    setText($('footer-mode'), DEMO
      ? 'demo=1 · 合成数据，不连接 deliveryd，所有操作只作用于本页内存'
      : 'GET /api/events/wait 长轮询 · 无定时轮询 · 断档自动重取快照');
    $('demo-external').hidden = !DEMO;
    const ov = state.overview || {};
    const diag = $('load-diagnostic');
    if (ov.loaded === false) {
      diag.hidden = false;
      diag.textContent = '资源配置尚未成功加载：' + (ov.source_diagnostic ? showValue(ov.source_diagnostic) : '未知原因') + '。新派发将等待有效配置；在飞执行不受影响。';
    } else diag.hidden = true;
  }
  function renderCursor() {
    const c = maxCursor();
    if (setText($('t-cursor'), c === undefined ? 'SEQ —' : 'SEQ #' + c)) bump($('t-cursor'));
  }
  function renderTelemetry() {
    const ov = state.overview || {};
    const sum = (key) => state.groups.reduce((n, g) => n + g[key], 0);
    const active = Array.isArray(ov.active_attempts) ? state.active.length : sum('confirmed') + sum('unknown');
    const queued = Array.isArray(ov.queued_attempts) ? state.queued.length : sum('queued');
    if (setText($('t-active'), active)) bump($('t-active'));
    if (setText($('t-queued'), queued)) bump($('t-queued'));
    if (setText($('t-reserve'), sum('hostReserve'))) bump($('t-reserve'));
    const rev = currentRevision();
    if (setText($('t-revision'), shortRev(rev))) bump($('t-revision'));
    $('t-revision').title = rev ? String(rev) : '';
    setText($('rev-badge'), '修订 ' + shortRev(rev));
    $('rev-badge').title = rev ? '配置修订 ' + rev + (ov.source_schema !== undefined ? ' · schema ' + ov.source_schema : '') : '配置修订';
    renderCursor();
  }
  function stagedMark(value, format) {
    if (value === undefined) return null;
    return h('span', { class: 'staged', title: '已暂存，尚未应用' }, '→ ' + (format ? format(value) : showValue(value)));
  }
  function quotaCell(g) {
    const fresh = isUnknown(g.freshness) ? null : String(g.freshness).toLowerCase();
    const freshBadge = fresh === 'fresh'
      ? h('span', { class: 'badge' }, '新鲜')
      : fresh === 'stale' || fresh === 'expired'
        ? h('span', { class: 'badge badge--warn' }, fresh === 'stale' ? '陈旧' : '已过期')
        : fresh ? h('span', { class: 'badge badge--muted' }, fresh) : h('span', { class: 'badge badge--muted' }, '未知');
    return h('div', { class: 'quota' },
      h('div', null, freshBadge, g.observedAt ? h('span', { class: 'quota__src' }, ' · ' + ago(g.observedAt)) : null),
      h('span', { class: 'quota__src' }, '来源 ', isUnknown(g.quotaSource) ? unknownMark() : h('span', { class: 'mono' }, g.quotaSource)),
      h('span', { class: 'quota__src' }, '余量 ', isUnknown(g.remaining) ? unknownMark() : h('span', { class: 'mono' }, showValue(g.remaining))));
  }
  function renderPool() {
    const body = $('pool-body');
    setText($('pool-count'), state.groups.length ? state.groups.length + ' 组' : '');
    if (!state.groups.length) {
      fill(body, h('tr', null, h('td', { colspan: 10, class: 'empty' }, state.overview ? '尚未配置资源组。' : '正在读取资源快照…')));
      return;
    }
    fill(body, state.groups.map((g) => {
      const st = state.staged.groups[g.name] || {};
      const used = g.reserved + g.confirmed + g.unknown;
      const cap = Math.max(g.effective, 1);
      const meter = h('progress', {
        class: cls('cap', g.effective === 0 ? 'is-off' : used >= g.effective && 'is-full'),
        max: cap, value: Math.min(used, cap),
        'aria-label': g.name + ' 受管占用 ' + used + ' / 有效上限 ' + g.effective,
      });
      return h('tr', { class: cls(g.name === state.editGroup && 'is-selected', !g.enabled && 'is-disabled') },
        h('td', null, h('span', { class: 'name mono' }, g.name), g.label ? h('span', { class: 'sub' }, g.label) : null),
        h('td', null, g.enabled ? h('span', { class: 'badge' }, '启用') : h('span', { class: 'badge badge--alert' }, '已停用'),
          stagedMark(st.enabled, (v) => (v ? '启用' : '停用'))),
        h('td', { class: 'r num' }, String(g.maxConcurrent), stagedMark(st.maxConcurrent)),
        h('td', { class: 'r num' }, String(g.hostReserve), stagedMark(st.hostReserve)),
        h('td', { class: 'r num' }, String(g.effective)),
        h('td', null, h('div', { class: 'occ' },
          h('span', { class: 'occ__nums', title: '预留 · 已确认运行 · 未知活跃' }, String(g.reserved), h('i', null, '·'), String(g.confirmed), h('i', null, '·'), String(g.unknown)),
          meter)),
        h('td', { class: 'r num' }, String(g.queued)),
        h('td', { class: 'r' }, h('span', { class: cls('badge mono', g.available > 0 ? '' : 'badge--muted') }, String(g.available))),
        h('td', null, quotaCell(g)),
        h('td', { class: 'r' }, h('button', { class: 'btn btn--small', type: 'button', 'data-edit': g.name, 'aria-label': '调整资源组 ' + g.name }, '调整')));
    }));
  }
  function renderProfiles() {
    const body = $('profile-body');
    const stagedCount = Object.keys(state.staged.options).length + Object.keys(state.staged.groups).length;
    const badge = $('staged-count');
    badge.hidden = stagedCount === 0;
    badge.textContent = stagedCount ? stagedCount + ' 项待应用' : '';
    if (!state.options.length) {
      fill(body, h('tr', null, h('td', { colspan: 5, class: 'empty' }, state.overview ? '尚无模型条目。' : '正在读取模型档位…')));
      return;
    }
    fill(body, state.options.map((o) => {
      const st = state.staged.options[o.id];
      const on = st ? st.enabled : o.enabled;
      const g = o.group ? groupByName(o.group) : null;
      const groupOff = g ? stagedGroupValue(g, 'enabled') === false : false;
      return h('tr', { class: cls(!on && 'is-disabled') },
        h('td', null,
          h('div', { class: 'model' },
            h('span', { class: 'name' }, o.model || o.label || '模型未声明'),
            o.effort ? h('span', { class: 'effort', title: '推理档' }, o.effort) : null,
            famBadge(o.modelFamily)),
          idTag(o.id, 'sub')),
        h('td', null,
          h('span', { class: 'host mono' }, o.harness || '宿主未声明'),
          availBadge(o)),
        h('td', null, o.roles.length ? h('div', { class: 'chips chips--start' }, o.roles.map((r) => h('span', { class: 'chip' }, r))) : unknownMark('未声明')),
        h('td', null, h('span', { class: 'mono' }, o.group || '—'), groupOff ? h('span', { class: 'sub' }, '组已停用 · 不参与筛选') : null),
        h('td', null,
          h('button', { class: 'switch', type: 'button', role: 'switch', 'aria-checked': String(on), 'data-option': o.id, 'aria-label': optionTitle(o) + ' · ' + shortId(o.id) + ' 受管派发' },
            h('span', { class: 'switch__track', 'aria-hidden': 'true' }), h('span', null, on ? '已启用' : '已停用')),
          st ? h('span', { class: 'staged' }, '待应用') : null));
    }));
  }
  function availBadge(o) {
    if (o.available === undefined && o.availability === undefined) return null;
    if (isAvailable(o)) {
      return h('span', { class: 'avail' }, h('span', { class: 'badge' }, '可派发'),
        o.basis ? h('small', { title: String(o.basis) }, reasonLabel(o.basis)) : null);
    }
    const code = blockReason(o);
    const info = reasonInfo(code);
    return h('span', { class: 'avail', title: info && info.hint ? info.hint : code },
      h('span', { class: cls('badge', reasonTone(code)) }, info ? info.label : code),
      info ? h('small', { class: 'code' }, code) : null);
  }
  // Zero-candidate guard: every option lacks a positive local signal -> show the bootstrap path.
  function renderResourceGuide() {
    const box = $('res-guide');
    const opts = state.options;
    const known = opts.filter((o) => o.available !== undefined || o.availability !== undefined);
    const signalBlocked = opts.filter((o) => !isAvailable(o) && SIGNAL_REASONS.has(blockReason(o).toUpperCase()));
    if (!opts.length || known.length !== opts.length || opts.some(isAvailable) || !signalBlocked.length) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    fill(box, guideBlock({
      tone: 'warn',
      eyebrow: 'Zero Candidates · 0 可派发',
      title: '当前没有任何可派发的模型档位',
      body: opts.length + ' 个档位中有 ' + signalBlocked.length + ' 个缺少本机正向可用信号（NO_POSITIVE_SIGNAL），其余为停用或不可用。派发会一直排队，直到宿主被真实探活确认。',
      steps: bootstrapSteps(),
    }));
    box.hidden = false;
  }
  function renderRouteForm() {
    const projectSel = $('rp-project');
    const keepProject = state.routeForm.project ?? state.projectId;
    fill(projectSel, state.projects.length
      ? state.projects.map((p) => h('option', { value: p.id, selected: p.id === keepProject }, p.name ? p.name + ' · ' + p.id : p.id))
      : h('option', { value: '' }, '— 尚无项目 —'));
    const roles = new Set(['test', 'develop', 'review', 'visual_review']);
    state.options.forEach((o) => o.roles.forEach((r) => roles.add(r)));
    // Per-role model families on offer, e.g. "visual_review · 独立审美复核 — Claude / Gemini".
    const familiesByRole = new Map();
    state.options.forEach((o) => {
      if (!o.modelFamily) return;
      o.roles.forEach((r) => {
        const set = familiesByRole.get(r) || new Set();
        set.add(FAMILY_LABELS[o.modelFamily] || o.modelFamily);
        familiesByRole.set(r, set);
      });
    });
    const roleSel = $('rp-role');
    const keepRole = state.routeForm.role ?? 'test';
    fill(roleSel, Array.from(roles).map((r) => {
      const fams = familiesByRole.get(r);
      const label = (ROLE_LABELS[r] || r) + (fams && fams.size ? ' — ' + Array.from(fams).join(' / ') : '');
      return h('option', { value: r, selected: r === keepRole }, label);
    }));
    const keepGroups = state.routeForm.groups;
    fill($('rp-groups'), state.groups.length
      ? state.groups.map((g) => h('label', { class: 'check' },
        h('input', { type: 'checkbox', value: g.name, checked: keepGroups ? keepGroups.includes(g.name) : true }),
        h('span', { class: 'mono' }, g.name), g.enabled ? null : h('span', { class: 'badge badge--alert' }, '停用')))
      : h('span', { class: 'note' }, '暂无资源组'));
  }
  function renderRoute() {
    const box = $('rp-result');
    const r = state.route ? state.route.result : null;
    if (!r) { box.hidden = true; $('dp-box').hidden = true; return; }
    const candidates = listify(r.candidates, 'option_id').map(normOption);
    const excluded = listify(pick(r.excluded, r.excluded_candidates), 'option_id').map(normOption);
    const excludedCount = excluded.length || asInt(r.exclusions && r.exclusions.count) || 0;
    const needsBootstrap = !candidates.length
      && (!excluded.length || excluded.some((o) => SIGNAL_REASONS.has(blockReason(o).toUpperCase())));
    const meta = (o) => h('span', { class: 'cand__meta' },
      o.harness ? h('span', { class: 'cand__host' }, o.harness) : '宿主未声明',
      o.group ? ['  ·  ', o.group] : null,
      '  ·  ', idTag(o.id));
    fill(box,
      h('div', { class: 'rp-summary' },
        h('strong', null, '合格候选 ' + candidates.length),
        h('span', null, '排除 ' + excludedCount),
        h('span', { class: 'badge badge--ink' }, '零占额预演'),
        r.configuration_revision ? h('span', { class: 'mono' }, '修订 ' + shortRev(r.configuration_revision)) : null,
        r.wait_reason ? h('span', { class: 'badge badge--warn' }, '等待 · ' + r.wait_reason) : null),
      h('h3', { class: 'rp-title' }, '合格候选（按链顺序）'),
      candidates.length
        ? h('ol', { class: 'cands' }, candidates.map((o) => h('li', { class: 'cand' },
          h('div', null, h('span', { class: 'cand__model' }, optionTitle(o)), famBadge(o.modelFamily, 'fam--inline'), meta(o)),
          h('div', { class: 'cand__reason' },
            h('span', { class: 'badge' }, reasonLabel(o.availability) || '可选'),
            o.basis && o.basis !== o.availability ? h('small', { title: showValue(o.basis) }, reasonLabel(showValue(o.basis))) : null))))
        : [
          h('p', { class: 'note' }, '当前没有合格候选；真实派发会进入排队并等待资源恢复。'),
          needsBootstrap ? guideBlock({
            tone: 'warn compact',
            eyebrow: '0 合格候选',
            title: '候选缺少本机正向可用信号',
            body: '排除原因以 NO_POSITIVE_SIGNAL 为主：宿主还没有被真实探活确认，CoCo 不会臆测其可用。',
            steps: bootstrapSteps(),
          }) : null,
        ],
      excluded.length ? h('h3', { class: 'rp-title' }, '排除与原因') : null,
      excluded.length
        ? h('ul', { class: 'cands' }, excluded.map((o) => {
          const reason = blockReason(o);
          const info = reasonInfo(reason);
          return h('li', { class: 'cand cand--excluded' },
            h('div', null, h('span', { class: 'cand__model' }, optionTitle(o)), famBadge(o.modelFamily, 'fam--inline'), meta(o)),
            h('div', { class: 'cand__reason' },
              h('span', { class: cls('badge', reasonTone(reason)) }, info ? info.label : h('span', { class: 'code' }, reason)),
              info ? h('small', { class: 'code' }, reason) : null,
              info && info.hint ? h('small', { class: 'cand__hint' }, info.hint) : null,
              o.detail ? h('small', null, showValue(o.detail)) : null));
        }))
        : null);
    const routeRole = state.route && state.route.request ? state.route.request.role : null;
    if (routeRole === 'visual_review') {
      box.appendChild(h('p', { class: 'note' },
        'visual_review 为独立只读视觉审美复核槽位，不通过普通任务派发（task.dispatch）执行；请在目标验证完成后使用 review.evaluate_visual 受管触发。'));
      box.hidden = false;
      $('dp-box').hidden = true;
      $('dp-status').textContent = '';
      return;
    }
    box.hidden = false;
    fill($('dp-option'), h('option', { value: '' }, '按候选链顺序'),
      candidates.map((o) => h('option', { value: o.id }, [optionTitle(o), o.harness, familyLabel(o.modelFamily)].filter(Boolean).join(' · ') + ' — ' + shortId(o.id))));
    $('dp-box').hidden = false;
    $('dp-status').textContent = '';
    syncDispatchButton();
  }
  function renderEditor() {
    const sel = $('ed-group');
    fill(sel, state.groups.length
      ? state.groups.map((g) => h('option', { value: g.name, selected: g.name === state.editGroup }, g.name + (g.label ? ' · ' + g.label : '')))
      : h('option', { value: '' }, '— 无资源组 —'));
    const g = groupByName(state.editGroup);
    const disabled = !g;
    for (const id of ['ed-enabled', 'ed-max', 'ed-reserve', 'ed-dryrun']) $(id).disabled = disabled;
    if (g) {
      $('ed-enabled').checked = stagedGroupValue(g, 'enabled');
      const max = stagedGroupValue(g, 'maxConcurrent');
      const reserve = stagedGroupValue(g, 'hostReserve');
      $('ed-max').value = max === null || Number.isNaN(max) ? '' : String(max);
      $('ed-reserve').value = reserve === null || Number.isNaN(reserve) ? '' : String(reserve);
    }
    renderEditorMeta();
  }
  function renderEditorMeta() {
    const base = state.baseRevision;
    setText($('ed-base'), '基于 ' + shortRev(base));
    $('ed-base').title = base ? '编辑基于配置修订 ' + base : '';
    const g = groupByName(state.editGroup);
    const eff = $('ed-effective');
    if (g) {
      const en = stagedGroupValue(g, 'enabled');
      const max = stagedGroupValue(g, 'maxConcurrent');
      const reserve = stagedGroupValue(g, 'hostReserve');
      const valid = Number.isInteger(max) && Number.isInteger(reserve);
      const next = !valid ? null : en === false ? 0 : Math.max(0, max - reserve);
      const changed = next !== g.effective;
      eff.classList.toggle('is-changed', changed);
      fill(eff, '有效受管上限 ', h('b', null, String(g.effective)),
        changed ? [h('span', { class: 'arrow' }, '→'), h('b', null, next === null ? '无效' : String(next))] : null,
        en === false ? '  · 停用后排除该组全部条目（GROUP_DISABLED）' : '  = maxConcurrent − hostReserve');
    } else eff.textContent = '';
    const stale = $('ed-stale');
    const cur = currentRevision();
    if (hasStaged() && base && cur && base !== cur) {
      stale.hidden = false;
      stale.textContent = '配置在你暂存期间已变更（基于 ' + shortRev(base) + '，当前 ' + shortRev(cur) + '）。预览或应用将触发冲突校验，不会覆盖外部修改。';
    } else stale.hidden = true;
    $('ed-reset').disabled = !hasStaged();
    $('ed-apply').disabled = !(state.dry && state.dry.fp === fingerprint()) || Boolean(state.conflict);
  }
  function diffTable(entries) {
    if (!entries.length) return h('p', { class: 'note' }, '没有字段差异。');
    return h('div', { class: 'diff-wrap' }, h('table', { class: 'diff' },
      h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'JSON Pointer'), h('th', { scope: 'col' }, '原值'), h('th', { scope: 'col' }, '新值'))),
      h('tbody', null, entries.map((e) => h('tr', null,
        h('td', { class: 'diff__path' }, e.path || '/', e.op ? h('span', { class: 'diff__none' }, ' ' + e.op) : null),
        h('td', null, e.before === undefined ? h('span', { class: 'diff__none' }, '—') : h('span', { class: 'diff__before' }, showValue(e.before))),
        h('td', null, e.after === undefined ? h('span', { class: 'diff__none' }, '—') : h('span', { class: 'diff__after' }, showValue(e.after))))))));
  }
  function renderDiffPanel() {
    const panel = $('ed-diff');
    if (!state.dry) { panel.hidden = true; return; }
    const r = state.dry.result;
    fill(panel,
      h('h3', null, '差异预览', h('span', { class: 'badge badge--ink' }, 'dry_run · 零落盘')),
      h('p', { class: 'diff-panel__meta mono' }, '修订 ' + shortRev(pick(r.previous_configuration_revision, state.baseRevision)) + '  →  ' + shortRev(r.target_configuration_revision)),
      diffTable(normDiff(r.diff)),
      h('p', { class: 'note spacer' }, '应用后仅约束新预留、重试与排队准入；当前执行中的 attempt 继续使用其冻结修订直至正常结束。'));
    panel.hidden = false;
  }
  function renderConflict() {
    const panel = $('cf-panel');
    const c = state.conflict;
    if (!c) { panel.hidden = true; return; }
    setText($('cf-expected'), shortRev(pick(c.expected_configuration_revision, state.baseRevision)));
    $('cf-expected').title = String(pick(c.expected_configuration_revision, state.baseRevision, ''));
    setText($('cf-actual'), shortRev(c.actual_configuration_revision));
    $('cf-actual').title = String(pick(c.actual_configuration_revision, ''));
    fill($('cf-diff'), h('p', { class: 'note' }, '外部差异（磁盘现值相对你的基线）'), diffTable(normDiff(c.diff)));
    const current = listify(c.current_groups, 'name').map(normGroup);
    fill($('cf-groups'), current.length
      ? [h('p', { class: 'note' }, '磁盘当前资源组'), h('div', { class: 'mini-groups' }, current.map((g) => h('span', { class: 'chip' },
        g.name + ' · ' + (g.enabled ? '启用' : '停用') + ' · 并发 ' + g.maxConcurrent + ' · 预留 ' + g.hostReserve)))]
      : null);
    panel.hidden = false;
    renderEditorMeta();
  }
  function renderAttempts() {
    const cur = currentRevision();
    const row = (a) => h('li', { class: 'attempt' },
      h('div', null,
        h('span', { class: 'attempt__title' }, [a.project, a.task].filter(Boolean).join(' / ') || a.id || 'attempt'),
        h('span', { class: 'sub mono' }, a.id || '')),
      stateBadge(a.state),
      h('div', { class: 'attempt__frozen' },
        h('span', { class: 'frozen-tag' }, '冻结'),
        h('span', { class: 'mono' }, [a.model, a.effort].filter(Boolean).join(' · ') || (a.optionId ? shortId(a.optionId) : '模型未声明')),
        a.harness ? h('span', null, '· ' + a.harness) : null,
        a.group ? h('span', null, '· ', h('span', { class: 'mono' }, a.group)) : null,
        h('span', null, '· 修订 ', h('span', { class: 'mono', title: a.revision ? String(a.revision) : '' }, shortRev(a.revision))),
        a.revision && cur && a.revision !== cur ? h('span', { class: 'badge badge--outline' }, '早于当前修订 · 保持不变') : null,
        a.since ? h('span', null, '· ' + ago(a.since)) : null));
    const activeList = $('att-active');
    const queuedList = $('att-queued');
    fill(activeList, state.active.length ? state.active.map(row) : h('li', { class: 'empty' }, state.overview ? '没有执行中的受管 attempt。' : '…'));
    fill(queuedList, state.queued.length ? state.queued.map(row) : h('li', { class: 'empty' }, state.overview ? '队列为空。' : '…'));
    setText($('att-count'), state.overview ? state.active.length + ' 执行 · ' + state.queued.length + ' 排队' : '');
  }
  function renderEvents() {
    const list = $('ev-list');
    if (!state.events.length) { fill(list, h('li', { class: 'empty' }, DEMO ? '演示事件将在操作后出现。' : '已订阅，等待新事件…')); return; }
    fill(list, state.events.slice(0, 14).map((e) => {
      const li = h('li', { class: e.fresh ? 'is-new' : '' },
        h('span', { class: 'seq' }, e.seq !== undefined && e.seq !== null ? '#' + e.seq : '—'),
        h('span', { class: 'kind' }, e.kind, e.scope ? h('span', { class: 'sub' }, e.scope) : null),
        h('span', { class: 'when' }, e.at ? ago(e.at) : '刚刚'));
      e.fresh = false;
      return li;
    }));
  }

  // ---------------------------------------------------------------- render: delivery
  function renderProjects() {
    const sel = $('dl-project');
    fill(sel,
      h('option', { value: '', selected: !state.projectId }, state.projects.length ? '— 选择项目 —' : '— 尚无项目 —'),
      state.projects.map((p) => h('option', { value: p.id, selected: p.id === state.projectId }, p.name ? p.name + ' · ' + p.id : p.id)));
    if (state.projectId && !state.projects.some((p) => p.id === state.projectId)) {
      sel.append(h('option', { value: state.projectId, selected: true }, state.projectId));
    }
  }
  function refList(item) {
    const refs = Object.entries(item).filter(([k, v]) => k !== 'code' && (k.endsWith('_id') || k.endsWith('_ref') || k === 'target_sha' || k === 'scope_label') && v !== null && v !== undefined && typeof v !== 'object');
    return refs.length ? h('div', { class: 'refs' }, refs.map(([k, v]) => h('span', { class: 'ref' }, k + '=' + (k === 'target_sha' ? shortSha(v) : v)))) : null;
  }
  const itemMessage = (i) => pick(i.message, i.summary, i.detail, i.reason, i.description, i.title);
  function deriveTiers(summary, tasks) {
    const target = pick(summary.deliver_to, summary.target_tier, summary.delivery_target, summary.target)
      || (tasks.some((t) => t.deliver_to === 'release') ? 'release' : tasks.some((t) => t.deliver_to === 'pr') ? 'pr' : tasks.some((t) => t.deliver_to === 'local') ? 'local' : undefined);
    const reached = new Set();
    for (const t of tasks) {
      if (t.completion_tier) reached.add(t.completion_tier);
      if (t.delivery_outcome === 'completed_local' || t.delivery_outcome === 'local_verified_remote_target_pending') reached.add('local');
      if (t.delivery_outcome === 'merged' || t.delivery_outcome === 'completed_pr') { reached.add('local'); reached.add('pr'); }
      if (t.delivery_outcome === 'released') { reached.add('local'); reached.add('pr'); reached.add('release'); }
    }
    const targetIndex = TIERS.findIndex((t) => t.key === target);
    const firstOpen = TIERS.findIndex((t) => !reached.has(t.key));
    return TIERS.map((tier, index) => {
      const at = (s, text) => ({ ...tier, state: s, text });
      if (targetIndex >= 0 && index > targetIndex) return at('beyond', '不在本轮目标');
      if (reached.has(tier.key)) return at('reached', '已达成（技术完成）');
      if (targetIndex < 0) return at('pending', '目标未声明');
      if (index === firstOpen) return at('current', index === targetIndex ? '当前目标 · 取证中' : '进行中');
      return at('pending', index === targetIndex ? '本轮目标 · 待达成' : '待达成');
    });
  }
  // project.brief(include_details=True) may carry oracle_preview / oracle_document_ref on detail entries keyed by oracle_id.
  function withOracleDetails(o, details) {
    if (!isObj(details)) return o;
    const id = pick(o.oracle_id, o.id);
    let merged = o;
    for (const list of Object.values(details)) {
      if (!Array.isArray(list)) continue;
      for (const d of list) {
        if (!isObj(d) || d.oracle_id === undefined || d.oracle_id !== id) continue;
        merged = { ...merged,
          oracle_preview: pick(merged.oracle_preview, d.oracle_preview),
          oracle_document_ref: pick(merged.oracle_document_ref, d.oracle_document_ref),
          oracle_document_path: pick(merged.oracle_document_path, d.oracle_document_path),
          oracle_candidate_paths: pick(merged.oracle_candidate_paths, d.oracle_candidate_paths) };
      }
    }
    return merged;
  }
  const PREVIEW_MAX_LINES = 14;
  const PREVIEW_MAX_CHARS = 900;
  // Normalise the Markdown body for display. Historical receipts may still carry a raw git patch:
  // only strip unified diff headers when both a `diff --git ` header and a `@@ ` hunk header exist,
  // and never drop added content lines (including `++ ...` inside hunk bodies).
  function previewBody(raw) {
    const src = String(raw).replace(/\r\n?/g, '\n');
    let body = src;
    if (/^diff --git /.test(src) && /^@@ /m.test(src)) {
      const out = [];
      let inHunk = false;
      for (const line of src.split('\n')) {
        if (line.startsWith('diff --git ')) {
          inHunk = false;
          continue;
        }
        if (line.startsWith('@@ ')) {
          inHunk = true;
          continue;
        }
        if (!inHunk) continue;
        if (line.startsWith('+')) out.push(line.slice(1));
        else if (line.startsWith(' ')) out.push(line.slice(1));
      }
      if (out.length) body = out.join('\n');
    }
    return body.replace(/^(?:[ \t]*\n)+/, '').replace(/\s+$/, '');
  }
  // Plain text only: the server-scrubbed preview is placed via text nodes, never parsed as markup.
  function oraclePreview(text, documentRef, documentPath) {
    let clipped = text.split('\n').slice(0, PREVIEW_MAX_LINES).join('\n');
    if (clipped.length > PREVIEW_MAX_CHARS) clipped = clipped.slice(0, PREVIEW_MAX_CHARS);
    const truncated = clipped.length < text.length;
    const pathText = typeof documentPath === 'string' && documentPath.trim() ? documentPath.trim() : '';
    return h('div', { class: 'oracle__preview' },
      h('p', { class: 'oracle__preview-label' }, 'Oracle 正文预览',
        h('span', { class: 'oracle__preview-fmt' }, 'Markdown'),
        pathText ? h('span', { class: 'oracle__preview-path', title: pathText }, pathText) : null,
        truncated ? h('span', { class: 'oracle__preview-more', title: documentRef ? String(documentRef) : null }, ' · 已截断，完整正文请用 object.get 读取 oracle_document_ref') : null),
      h('pre', { class: 'oracle__preview-text', tabindex: '0', 'aria-label': 'Oracle 正文预览（Markdown 纯文本）' },
        truncated ? clipped.replace(/\s+$/, '') + '\n…' : clipped));
  }
  // R27.3 project.brief.local_delivery_summary: the accepted local record vs. whether the target branch already contains it.
  const commitSha = (c) => (isObj(c) ? pick(c.sha, c.commit, c.commit_sha, c.revision) : c);
  function localIntegrationBlock(summary, ps) {
    const branch = String(pick(summary.target_branch, ps.target_branch, '目标分支'));
    const flag = summary.integrated_into_target_branch;
    const integrated = flag === true;
    const tone = integrated ? 'merged' : flag === false ? 'pending' : 'unknown';
    const status = integrated ? '已并入 ' + branch : flag === false ? '尚未并入 ' + branch : '无法确认是否已并入 ' + branch;
    const note = typeof summary.integration_note === 'string' ? summary.integration_note.trim() : '';
    const dir = typeof summary.materialized_delivery_dir === 'string' ? summary.materialized_delivery_dir.trim() : '';
    const materialize = commandText(summary.materialize_command);
    const recs = (Array.isArray(summary.recommended_integration_commands) ? summary.recommended_integration_commands : []).map(commandText).filter(Boolean);
    const commits = (Array.isArray(summary.verified_commits) ? summary.verified_commits : []).map(commitSha).filter((s) => typeof s === 'string' && s);
    const head = pick(summary.target_branch_head);
    const verification = pick(summary.latest_passed_verification_id);
    const fact = (label, value) => h('div', { class: 'ldi__fact' }, h('dt', null, label), h('dd', null, value));
    const label = (text, code) => h('p', { class: 'ldi__label' }, text, code ? h('span', { class: 'code' }, code) : null);
    const recRows = recs.map((c, i) => cmdBlock(c, '复制集成命令 ' + (i + 1)));
    return h('section', { class: cls('ldi', 'ldi--' + tone), 'aria-label': '本地交付 · ' + branch + ' 集成状态' },
      h('header', { class: 'ldi__head' },
        h('div', null,
          h('p', { class: 'ldi__eyebrow' }, 'Local Delivery · 目标分支集成'),
          h('p', { class: 'ldi__title' }, '已验收本地记录')),
        h('span', {
          class: cls('ldi__pill', 'ldi__pill--' + tone),
          title: integrated ? '只读检测：' + branch + ' 已包含全部已验收提交' : flag === false ? '只读检测：' + branch + ' 尚未包含全部已验收提交' : '简报未提供可信的集成检测结果',
        }, status)),
      note ? h('p', { class: 'ldi__note' }, note) : null,
      verification || commits.length || head ? h('dl', { class: 'ldi__facts' },
        verification ? fact('最新通过的本地验收', idTag(verification)) : null,
        commits.length ? fact('已验收提交', h('span', { class: 'ldi__shas' }, commits.map((s) => h('span', { class: 'ldi__sha mono', title: s }, shortSha(s))))) : null,
        head ? fact(branch + ' HEAD', h('span', { class: 'mono', title: String(head) }, shortSha(head))) : null) : null,
      dir ? h('div', { class: 'ldi__section' }, label('可运行交付目录'), h('code', { class: 'ldi__path', title: dir }, dir)) : null,
      materialize ? h('div', { class: 'ldi__section' },
        label('物化可运行目录', 'verification.materialize_local'),
        cmdBlock(materialize, '复制物化命令'),
        h('p', { class: 'ldi__hint' }, '只读物化：按已通过的本地验收回执组装干净目录，树摘要与 combined_tree 一致；不写入源码仓库，也不改写 ' + branch + '。')) : null,
      recs.length ? (integrated
        ? h('details', { class: 'ldi__more' },
          h('summary', null, '此前建议的集成命令 · ' + recs.length + ' 条（已并入，无需再执行）'),
          recRows)
        : h('div', { class: 'ldi__section' },
          label('按需并入 ' + branch, recs.length + ' 条命令'),
          recRows,
          h('p', { class: 'ldi__hint' }, '控制台只提供复制，不会代为执行；是否合入 ' + branch + ' 只由项目负责人决定。'))) : null);
  }
  // project_summary.local_delivery_complete: every live task is DONE locally with 0 gaps / 0 decisions.
  function localDoneBlock(b, ps, tasks) {
    const live = tasks.filter((t) => !['CANCELLED', 'SUPERSEDED'].includes(String(t.state || '').toUpperCase()));
    const done = live.filter((t) => String(t.state || '').toUpperCase() === 'DONE').length;
    const gaps = listify(b.evidence_gaps, 'code').length;
    const decisions = listify(b.pending_decisions, 'code').length;
    const runState = ps.state ? String(ps.state) : 'EXECUTING';
    const contract = (command) => "deliveryctl command.contract --payload '" + JSON.stringify({ command }) + "'";
    return guideBlock({
      tone: 'done',
      eyebrow: 'Local Delivery Complete · 本地交付已完成',
      title: '全部本地任务已完成',
      body: '本轮没有仍在执行的工作：全部任务均已 DONE（completed_local），技术证据缺口与待决事项均为 0。'
        + '顶层运行态保持 ' + runState + ' 只是让项目继续开放：可用 change.propose 追加同项目的下一轮迭代，或冻结候选进入人工验收与发布。',
      facts: [
        [h('b', null, done + ' / ' + live.length), ' 任务 DONE'],
        [h('span', { class: 'mono' }, 'completed_local')],
        ['缺口 ', h('b', null, String(gaps)), ' · 待决 ', h('b', null, String(decisions))],
        ['运行态 ', h('span', { class: 'mono' }, runState), ' · 保持开放'],
      ],
      steps: [
        { summary: '追加同项目的下一轮迭代', code: 'change.propose', command: contract('change.propose'),
          note: '先查看 change.propose 的必填字段；提案经 decision.submit 裁决、change.apply 应用后，新任务在同一项目中继续派发。' },
        { summary: '或冻结候选，进入人工验收 / 发布', code: 'candidate.freeze', command: contract('candidate.freeze'),
          note: '技术完成不等于人工验收：只有项目负责人可将候选标记 verified、合入 main 或批准发布。' },
      ],
      foot: '控制台只提供复制，不会代为执行命令；请在终端以操作员身份运行。',
    });
  }
  function renderBrief() {
    const empty = $('dl-empty');
    const body = $('dl-body');
    const b = state.brief;
    if (!state.projectId || !b) {
      body.hidden = true;
      empty.hidden = false;
      empty.textContent = !state.projectId
        ? (state.projects.length ? '选择一个项目以加载交付简报。' : '尚无已登记项目；登记后这里会显示 project.brief。')
        : (state.overview ? '该项目暂无可用简报，或简报尚在生成。' : '正在读取交付简报…');
      return;
    }
    empty.hidden = true;
    body.hidden = false;
    const ps = isObj(b.project_summary) ? b.project_summary : {};
    const tasks = listify(b.tasks, 'task_id');
    const oracles = listify(b.oracles, 'oracle_id');

    setText($('bl-name'), pick(ps.name, ps.project_id, state.projectId));
    setText($('bl-goal'), pick(ps.goal, ps.summary, ps.description, ps.objective, '') || '');
    $('bl-goal').hidden = !$('bl-goal').textContent;
    setText($('bl-meta'), [pick(ps.project_id, state.projectId), ps.run_id ? 'run ' + ps.run_id : null, ps.target_branch ? '→ ' + ps.target_branch : null].filter(Boolean).join(' · '));
    const st = $('bl-state');
    const localDone = ps.local_delivery_complete === true;
    st.className = cls('badge', localDone ? 'badge--done' : STATE_TONE[ps.state] && 'badge--' + STATE_TONE[ps.state]);
    st.textContent = localDone
      ? '本地已完成' + (ps.state ? ' · ' + ps.state : '')
      : ps.state ? (STATE_LABELS[ps.state] || ps.state) : '';
    st.title = localDone ? '全部本地任务已完成（completed_local）；顶层运行态保持开放以便追加迭代或进入候选验收。' : '';
    fill($('dl-flow'), deriveTiers(ps, tasks).map((t) => h('li', { 'data-state': t.state, 'aria-current': t.state === 'current' ? 'step' : null },
      h('span', { class: 'flow__tier' }, t.tier), h('span', { class: 'flow__label' }, t.label), h('span', { class: 'flow__state' }, t.text))));
    const confirmed = ps.baseline_confirmed === true || (ps.baseline_confirmed === undefined && Boolean(ps.baseline_ref));
    setText($('bl-note'), confirmed
      ? '基线已确认' + (ps.baseline_ref ? ' · ' + ps.baseline_ref : '') + '。Agent 交付至多到达技术完成；verified、合入 main 与发布只由项目负责人决定。'
      : '基线尚未确认：确认前不会提交计划或启动受管 Worker（见“需要人的决定”）。');
    const { notStarted } = renderNextActions(b, ps, tasks, oracles);
    renderVisualReview(b);

    const gaps = listify(b.evidence_gaps, 'code');
    setText($('gap-count'), gaps.length ? gaps.length + ' 项' : notStarted ? '未开始' : '');
    fill($('gap-list'), gaps.length
      ? gaps.map((g) => h('li', { class: 'gap' },
        h('div', { class: 'gap__head' }, h('span', { class: 'gap__title' }, GAP_LABELS[g.code] || g.code || '技术缺口'), h('span', { class: 'badge badge--warn' }, h('span', { class: 'code' }, g.code || '—'))),
        itemMessage(g) ? h('p', { class: 'gap__msg' }, itemMessage(g)) : null,
        refList(g)))
      : notStarted
        ? h('li', { class: 'not-started' }, h('strong', null, '0 项缺口 ≠ 可交付'), h('span', null, '账本中还没有任务与 Oracle，缺口无从计算。先完成上方的下一步。'))
        : h('li', { class: 'all-clear' }, '账本中没有未补齐的技术证据。'));

    const decisions = listify(b.pending_decisions, 'code');
    setText($('dec-count'), decisions.length ? decisions.length + ' 项待决' : '');
    fill($('dec-list'), decisions.length
      ? decisions.map((d) => {
        const label = DECISION_LABELS[d.code] || [d.code || '人工决定', ''];
        return h('li', { class: 'decision' },
          h('div', { class: 'decision__head' }, h('span', { class: 'decision__title' }, label[0]), h('span', { class: 'badge badge--ink' }, h('span', { class: 'code' }, d.code || '—'))),
          label[1] ? h('p', { class: 'decision__q' }, label[1]) : null,
          itemMessage(d) ? h('p', { class: 'decision__msg' }, itemMessage(d)) : null,
          refList(d));
      })
      : h('li', { class: 'all-clear' }, '当前没有等待项目负责人裁决的事项。'));

    const counts = listify(b.task_counts, 'state');
    fill($('tk-counts'), counts.map((c) => h('span', { class: 'chip' }, STATE_LABELS[c.state] || c.state, h('b', null, showValue(pick(c.value, c.count, 0))))));
    fill($('tk-body'), tasks.length
      ? tasks.map((t) => h('tr', null,
        h('td', null, h('span', { class: 'name mono' }, t.task_id), t.role ? h('span', { class: 'sub' }, t.role) : null),
        h('td', null, stateBadge(t.state)),
        h('td', null, t.deliver_to ? TIER_LABELS[t.deliver_to] || t.deliver_to : '—', t.deliver_to ? h('span', { class: 'sub mono' }, t.deliver_to) : null),
        h('td', null, t.completion_tier ? h('span', { class: 'badge' }, TIER_LABELS[t.completion_tier] || t.completion_tier) : h('span', { class: 'diff__none' }, '—')),
        h('td', null, t.delivery_outcome ? [OUTCOME_LABELS[t.delivery_outcome] || t.delivery_outcome, h('span', { class: 'sub mono' }, t.delivery_outcome)] : h('span', { class: 'diff__none' }, '—'))))
      : h('tr', null, h('td', { colspan: 5, class: 'empty' }, notStarted ? '尚无已提交计划的任务 · 下一步见页首引导。' : '尚无已提交计划的任务。')));

    renderFailedVerifications(b);

    let verified = [];
    if (isObj(b.verified_evidence) && (Array.isArray(b.verified_evidence.tasks) || Array.isArray(b.verified_evidence.local_verifications))) {
      for (const v of (Array.isArray(b.verified_evidence.local_verifications) ? b.verified_evidence.local_verifications : [])) {
        if (isObj(v) && !isFailedRecord(v)) verified.push({ ...v, kind: v.kind || '本地验证' });
      }
      for (const t of (Array.isArray(b.verified_evidence.tasks) ? b.verified_evidence.tasks : [])) {
        if (isObj(t)) verified.push({ ...t, kind: t.kind || '已完成任务' });
      }
    } else {
      verified = listify(b.verified_evidence, 'evidence_ref');
    }
    fill($('ve-list'), verified.length
      ? verified.map((v) => h('li', { class: 'evidence__item' },
        h('span', { class: 'evidence__id' }, String(pick(v.verification_id, v.review_id, v.task_id, v.evidence_ref, v.id, '证据'))),
        v.kind ? h('span', { class: 'badge badge--outline' }, v.kind) : h('span'),
        h('span', { class: 'evidence__meta' },
          [v.task_id && (v.verification_id || v.review_id) ? ['任务 ', h('span', { class: 'mono' }, v.task_id)] : null,
            v.develop_task_id ? ['开发任务 ', h('span', { class: 'mono' }, v.develop_task_id)] : null,
            v.test_task_id ? ['  · 测试任务 ', h('span', { class: 'mono' }, v.test_task_id)] : null,
            v.delivery_outcome ? ['  · ', OUTCOME_LABELS[v.delivery_outcome] || v.delivery_outcome] : null,
            v.outcome ? ['  · ', v.outcome] : null,
            v.status ? ['  · ', v.status] : null,
            v.target_sha ? ['  · SHA ', h('span', { class: 'mono' }, shortSha(v.target_sha))] : null,
            v.verified_output_ref ? ['  · ', h('span', { class: 'mono' }, v.verified_output_ref)] : null,
            v.evidence_ref && (v.verification_id || v.review_id) ? ['  · ', h('span', { class: 'mono' }, v.evidence_ref)] : null])))
      : h('li', { class: 'all-clear' }, '尚无绑定账本的已验证证据。'));

    fill($('or-list'), oracles.length
      ? oracles.map((base) => {
        const o = withOracleDetails(base, b.details);
        const preview = typeof o.oracle_preview === 'string' ? previewBody(o.oracle_preview) : '';
        const s = String(pick(o.state, o.status, '')).toLowerCase();
        const badge = s === 'accepted' || s === 'reviewed'
          ? h('span', { class: 'badge' }, '已审')
          : s === 'draft' ? h('span', { class: 'badge badge--warn' }, '草案待审')
            : s === 'rejected' ? h('span', { class: 'badge badge--alert' }, '已驳回')
              : h('span', { class: 'badge badge--muted' }, s || '未知');
        return h('li', { class: 'oracle' },
          h('span', { class: 'oracle__id' }, String(pick(o.oracle_id, o.id, 'oracle'))), badge,
          h('span', { class: 'oracle__meta' },
            o.task_id ? ['任务 ', h('span', { class: 'mono' }, o.task_id)] : null,
            o.revision !== undefined ? ['  · 修订 ', h('span', { class: 'mono' }, String(o.revision))] : null,
            o.oracle_document_ref ? [o.task_id || o.revision !== undefined ? '  · ' : '', '正文 ', h('span', { class: 'mono', title: String(o.oracle_document_ref) }, shortId(o.oracle_document_ref))] : null),
          preview ? oraclePreview(preview, o.oracle_document_ref, o.oracle_document_path) : null);
      })
      : h('li', { class: 'all-clear' }, '尚无 Oracle 记录。'));

    const crs = isObj(b.cross_review_summary) ? b.cross_review_summary : {};
    const status = String(pick(crs.status, 'not_requested'));
    const crBadge = $('cr-status');
    crBadge.className = cls('badge', status === 'review_covered' ? '' : status === 'review_pending' ? 'badge--warn' : 'badge--muted');
    crBadge.textContent = status === 'review_covered' ? '已覆盖 · review_covered' : status === 'review_pending' ? '待审 · review_pending' : '未请求 · ' + status;
    setText($('cr-sha'), crs.target_sha ? String(crs.target_sha) : '未绑定候选 SHA');
    const scopeNames = (v) => (Array.isArray(v) ? v.map((x) => (isObj(x) ? String(pick(x.scope_label, x.scope, x.label, JSON.stringify(x))) : String(x))) : isObj(v) ? Object.keys(v) : v ? [String(v)] : []);
    let covered = scopeNames(pick(crs.covered_scopes, crs.covered));
    let pending = scopeNames(pick(crs.pending_scopes, crs.pending, crs.uncovered_scopes, crs.missing_scopes));
    if (!covered.length && !pending.length && isObj(crs.scopes)) {
      covered = Object.entries(crs.scopes).filter(([, v]) => /covered|pass/i.test(showValue(v))).map(([k]) => k);
      pending = Object.keys(crs.scopes).filter((k) => !covered.includes(k));
    }
    fill($('cr-covered'), covered.length ? covered.map((s) => h('li', null, s)) : h('li', { class: 'none' }, '无'));
    fill($('cr-pending'), pending.length ? pending.map((s) => h('li', null, s)) : h('li', { class: 'none' }, '无'));

    const rs = isObj(b.resource_summary) ? b.resource_summary : {};
    const rsEntries = Object.entries(rs);
    if (!('quota_source' in rs)) rsEntries.unshift(['quota_source', undefined]);
    fill($('rs-list'), rsEntries.map(([k, v]) => h('div', null,
      h('dt', { class: 'mono' }, k),
      h('dd', null, k === 'quota_source' && isUnknown(v) ? unknownMark('未知 · 无实测来源') : k.includes('revision') ? h('span', { class: 'mono', title: String(v) }, shortRev(v)) : h('span', { class: 'mono' }, showValue(v))))));

    $('raw-md').textContent = typeof b.markdown === 'string' && b.markdown.trim() ? b.markdown : '（简报未提供 Markdown）';
    $('raw-json').textContent = JSON.stringify(b, null, 2);
  }
  // ---------------------------------------------------------------- R90 · 独立视觉审美复核
  // project.brief.visual_review_summary (+ details.visual_reviews): slot readiness, latest dual-axis verdict,
  // author -> reviewer model-family provenance and findings. Read-only display; the console never records a verdict.
  const strArr = (v) => (Array.isArray(v) ? v : v === undefined || v === null || v === '' ? [] : [v])
    .filter((x) => x !== null && x !== undefined && String(x).trim() !== '').map((x) => String(x).trim());
  const uniq = (list) => Array.from(new Set(list));
  function whenText(v) {
    if (typeof v === 'number' && Number.isFinite(v)) return ago(new Date(v < 1e12 ? v * 1000 : v).toISOString());
    return typeof v === 'string' && v ? ago(v) : '';
  }
  const verdictKey = (r) => {
    const v = isObj(r) ? String(r.verdict || '').toUpperCase() : '';
    return v === 'PASS' || v === 'NEEDS_POLISH' ? v : '';
  };
  const VERDICT_VIEW = {
    PASS: { tone: 'pass', word: 'PASS', label: '通过 · 双轴达标' },
    NEEDS_POLISH: { tone: 'polish', word: 'NEEDS_POLISH', label: '需打磨 · 暂不可冻结候选' },
    '': { tone: 'pending', word: '待复核', label: '尚无可采信的判定' },
  };
  const RELATION_VIEW = {
    hetero: ['异家交叉复核', '审阅模型家族不在作者家族之内，可规避同源审美盲区。'],
    same: ['同家族复核 · same_family_warning', '审阅与作者同属一个模型家族：仅在无异家候选时允许，判定存在同源偏好风险。'],
    unknown: ['家族溯源不完整', '缺少作者或审阅模型家族（手工复核可能未附 reviewer_model），无法判定是否异家。'],
  };
  function slotView(s) {
    if (s.slot_configured === true && s.slot_available === true) {
      return { tone: 'ready', label: '已就绪',
        text: '需要视觉复核时，next_actions 推荐 review.evaluate_visual：受管只读派发到独立审美槽位，默认优先选择与作者不同家族的候选。' };
    }
    if (s.slot_configured === true) {
      return { tone: 'idle', label: '已配置暂不可用',
        text: '已登记 visual_review 角色，但当前暂无可派发候选（可能宿主尚未探活、条目/资源组已停用、并发名额已满或缺少受管适配器）；在此之前沿用 Leader 手工 review.record_visual。' };
    }
    if (s.slot_configured === false) {
      return { tone: 'manual', label: '未配置・手工降级',
        text: '资源池未登记 visual_review 角色：视觉复核优雅降级为 Leader 手工 review.record_visual。在 resources.json 的 pool 中登记该角色即可启用独立槽位。' };
    }
    return { tone: 'unknown', label: '槽位状态未知',
      text: '简报未提供 slot_configured / slot_available；不做推算，按 Leader 手工 review.record_visual 流程处理。' };
  }
  function visualProvenance(s, latest) {
    const rp = isObj(s.reviewer_provenance) ? s.reviewer_provenance : {};
    const ap = isObj(s.author_provenance) ? s.author_provenance : {};
    const lr = isObj(latest) ? latest : {};
    const reviewer = {
      model: pick(rp.reviewer_model, rp.model, lr.reviewer_model),
      family: familyKey(pick(rp.reviewer_family, rp.model_family, rp.family, lr.reviewer_family)),
      harness: pick(rp.reviewer_harness, rp.harness, lr.reviewer_harness),
      effort: pick(rp.reviewer_effort, rp.effort, lr.reviewer_effort),
      id: pick(rp.reviewer_id, lr.reviewer_id),
    };
    const families = uniq(strArr(pick(ap.author_families, ap.families, lr.author_families)).map(familyKey).filter(Boolean));
    const models = uniq(strArr(pick(ap.author_models, ap.models, lr.author_models)));
    const flagged = [rp.same_family_warning, ap.same_family_warning, s.same_family_warning, lr.same_family_warning].some((v) => v === true);
    const overlap = Boolean(reviewer.family) && families.includes(reviewer.family);
    const relation = flagged || overlap ? 'same' : reviewer.family && families.length ? 'hetero' : 'unknown';
    return { reviewer, author: { families, models }, relation, evidence: pick(lr.evidence_ref, rp.evidence_ref) };
  }
  const sourceInfo = (src) => VISUAL_SOURCES[String(src || '')] || null;
  function sourceTag(src) {
    const info = sourceInfo(src);
    return h('span', { class: cls('vr-source', 'vr-source--' + (info ? src : 'unknown')), title: info ? info.hint : '简报未声明 review_source' },
      info ? info.label : '来源未声明', src ? h('span', { class: 'code' }, String(src)) : null);
  }
  function axisPill(label, key, value) {
    const st = value === true ? 'pass' : value === false ? 'fail' : 'na';
    return h('span', { class: 'vr-axis', 'data-state': st, title: key },
      h('span', { class: 'vr-axis__mark', 'aria-hidden': 'true' }),
      h('span', { class: 'vr-axis__label' }, label),
      h('span', { class: 'vr-axis__state' }, st === 'pass' ? '通过' : st === 'fail' ? '未通过' : '未报告'));
  }
  function visualCandidate(c) {
    const st = c.available === true ? 'up' : c.available === false ? 'down' : 'unknown';
    return h('li', { class: 'vr-cand', 'data-state': st, title: c.id },
      h('span', { class: 'vr-cand__dot', 'aria-hidden': 'true' }),
      h('span', { class: 'vr-cand__main' },
        h('span', { class: 'vr-cand__model' }, c.model || c.label || shortId(c.id)),
        c.effort ? h('span', { class: 'effort', title: '推理档' }, c.effort) : null,
        famBadge(c.modelFamily)),
      h('span', { class: 'vr-cand__meta' },
        c.harness ? h('span', { class: 'mono' }, c.harness) : '宿主未声明',
        h('span', { class: 'vr-cand__state' }, st === 'up' ? '可派发' : st === 'down' ? '暂不可用' : '可用性未知')));
  }
  function provenanceStrip(prov) {
    const { reviewer, author, relation } = prov;
    const [relLabel, relWhy] = RELATION_VIEW[relation];
    const reviewerLine = [reviewer.model, reviewer.effort, reviewer.harness].filter(Boolean).join(' · ') || reviewer.id;
    return h('div', { class: 'vr-prov', 'data-relation': relation, role: 'group', 'aria-label': '作者 → 审阅 溯源回执' },
      h('div', { class: 'vr-prov__side' },
        h('p', { class: 'vr-prov__label' }, '作者', h('span', { class: 'code' }, 'author_provenance')),
        h('div', { class: 'vr-prov__fams' }, author.families.length ? author.families.map((f) => famBadge(f)) : unknownMark('家族未知')),
        author.models.length ? h('p', { class: 'vr-prov__models mono' }, author.models.join(' · ')) : null),
      h('span', { class: 'vr-prov__arrow', 'aria-hidden': 'true' }, '→'),
      h('div', { class: 'vr-prov__side' },
        h('p', { class: 'vr-prov__label' }, '审阅', h('span', { class: 'code' }, 'reviewer_provenance')),
        h('div', { class: 'vr-prov__fams' }, famBadge(reviewer.family) || unknownMark('家族未知')),
        reviewerLine ? h('p', { class: 'vr-prov__models mono' }, reviewerLine) : null),
      h('p', { class: 'vr-prov__verdict' },
        h('span', { class: 'vr-prov__rel' }, relLabel),
        h('span', { class: 'vr-prov__why' }, relWhy),
        prov.evidence ? h('span', { class: 'vr-prov__ref' }, '回执 ', idTag(prov.evidence)) : null));
  }
  function renderVisualReview(b) {
    const card = $('vr-card');
    const s = isObj(b.visual_review_summary) ? b.visual_review_summary : null;
    const details = isObj(b.details) ? b.details : {};
    const history = (Array.isArray(details.visual_reviews) ? details.visual_reviews : []).filter(isObj);
    if (!s && !history.length) { card.hidden = true; return; }
    card.hidden = false;
    const vrs = s || {};
    const latest = isObj(vrs.latest_review) ? vrs.latest_review : history.length ? history[history.length - 1] : null;

    const req = $('vr-required');
    req.className = cls('badge', vrs.required === true ? 'badge--ink' : 'badge--outline');
    req.textContent = vrs.required === true ? '本轮需要视觉复核' : vrs.required === false ? '本轮无需视觉复核' : '';
    const approved = vrs.current_verification_approved === true;
    const appr = $('vr-approval');
    appr.className = cls('badge', approved ? 'badge--done' : 'badge--warn');
    appr.textContent = approved ? '当前验证已获视觉 PASS' : vrs.required === true ? '当前验证待视觉复核' : '';

    // Slot column: configured / available state + configured_candidates with model_family badges.
    const slot = slotView(vrs);
    const cands = listify(vrs.configured_candidates, 'option_id').map(normOption);
    const up = cands.filter((c) => c.available === true).length;
    fill($('vr-slot'),
      h('div', { class: 'vr-slot', 'data-tone': slot.tone },
        h('span', { class: 'vr-slot__pill' }, slot.label),
        h('p', { class: 'vr-slot__text' }, slot.text)),
      h('div', { class: 'vr-cands' },
        h('p', { class: 'vr-cands__label' }, '已配置候选',
          h('span', { class: 'vr-cands__count mono' }, cands.length ? up + ' / ' + cands.length + ' 可派发' : '0')),
        cands.length
          ? h('ul', { class: 'vr-cands__list' }, cands.map(visualCandidate))
          : h('p', { class: 'vr-cands__none' }, '资源池中没有登记 visual_review 角色的候选。')),
      slot.tone === 'idle' ? cmdBlock(BOOTSTRAP_COMMAND, '复制宿主探活命令') : null);

    // Verdict column: latest review, dual axes, provenance receipt, summary + findings (or a graceful empty state).
    const ready = slot.tone === 'ready';
    if (!latest) {
      fill($('vr-latest'), h('div', { class: 'vr-empty' },
        h('span', { class: 'vr-empty__word mono' }, '待复核'),
        h('p', { class: 'vr-empty__title' }, '尚无视觉复核记录'),
        h('p', { class: 'vr-empty__text' }, ready
          ? '本地验证通过且留有持久化截图后，可由 review.evaluate_visual 派发独立只读审美复核；结果会以双轴判定与溯源回执出现在这里。'
          : '本地验证通过且留有持久化截图后，由 Leader 查看 verification.screenshots 并以 review.record_visual 记录判定。'),
        vrs.verification_id ? h('p', { class: 'vr-empty__bind' }, '当前验证 ', idTag(vrs.verification_id)) : null));
    } else {
      const vk = verdictKey(latest);
      const view = VERDICT_VIEW[vk];
      const source = pick(vrs.latest_review_source, latest.review_source);
      const independent = [vrs.independent_readonly, latest.independent_readonly].find((v) => typeof v === 'boolean');
      const findings = strArr(latest.findings);
      const summary = typeof latest.summary === 'string' ? latest.summary.trim() : '';
      const bound = pick(latest.verification_id);
      const stale = Boolean(bound && vrs.verification_id && bound !== vrs.verification_id);
      const when = whenText(pick(latest.recorded_at, latest.created_at, latest.updated_at));
      fill($('vr-latest'),
        h('div', { class: 'vr-hero', 'data-tone': view.tone },
          h('div', { class: 'vr-hero__verdict' },
            h('span', { class: 'vr-hero__word mono' }, view.word),
            h('span', { class: 'vr-hero__label' }, view.label)),
          h('div', { class: 'vr-hero__meta' },
            sourceTag(source),
            independent === true ? h('span', { class: 'badge' }, '上下文隔离 · 只读')
              : independent === false ? h('span', { class: 'badge badge--muted', title: 'independent_readonly = false' }, '非独立只读') : null,
            bound ? h('span', { class: 'vr-hero__bind' }, '验证 ', idTag(bound)) : null,
            when ? h('span', { class: 'vr-hero__when' }, when) : null)),
        stale ? h('p', { class: 'vr-stale' }, '该判定绑定较早的验证 ', idTag(bound), '；当前验证 ', idTag(vrs.verification_id), ' 尚未复核，不计入候选冻结。') : null,
        h('div', { class: 'vr-axes', role: 'group', 'aria-label': '双轴判定' },
          axisPill('人体工学', 'ergonomics_passed', latest.ergonomics_passed),
          axisPill('视觉审美', 'aesthetics_passed', latest.aesthetics_passed)),
        provenanceStrip(visualProvenance(vrs, latest)),
        summary ? h('p', { class: 'vr-summary' }, summary) : null,
        findings.length
          ? h('div', { class: 'vr-findings' },
            h('p', { class: 'vr-findings__label' }, '复核发现', h('b', null, String(findings.length))),
            h('ol', { class: 'vr-findings__list' }, findings.map((f) => h('li', null, f))))
          : h('p', { class: 'vr-findings__none' }, vk === 'PASS' ? '未记录待改进项。' : '判定未附带 findings。'));
    }

    // Ledger: details.visual_reviews for the current run, newest first; keeps the user's open/closed choice across refreshes.
    const box = $('vr-history');
    if (!history.length) { box.hidden = true; box.replaceChildren(); return; }
    const prev = box.querySelector('details');
    const latestId = latest ? latest.review_id : undefined;
    fill(box, h('details', { class: 'vr-ledger', open: prev ? prev.open : false },
      h('summary', null, '本轮复核记录', h('span', { class: 'mono' }, 'details.visual_reviews · ' + history.length)),
      h('ol', { class: 'vr-ledger__list' }, history.slice().reverse().map((r) => {
        const vk = verdictKey(r);
        const info = sourceInfo(r.review_source);
        const when = whenText(pick(r.recorded_at, r.created_at, r.updated_at));
        const axes = [['人体工学', r.ergonomics_passed], ['视觉审美', r.aesthetics_passed]]
          .filter(([, v]) => typeof v === 'boolean').map(([k, v]) => k + (v ? ' ✓' : ' ✕')).join(' · ');
        return h('li', { class: 'vr-row', 'data-current': latestId !== undefined && r.review_id === latestId ? 'true' : null },
          h('span', { class: cls('badge', vk === 'PASS' ? 'badge--done' : vk === 'NEEDS_POLISH' ? 'badge--warn' : 'badge--muted') }, vk || '未知'),
          h('span', { class: 'vr-row__who' },
            famBadge(r.reviewer_family),
            h('span', null, pick(r.reviewer_model, r.reviewer_id, '审阅者未声明')),
            h('span', { class: 'vr-row__src' }, info ? info.label : '来源未声明'),
            r.same_family_warning === true ? h('span', { class: 'badge badge--warn' }, '同家族') : null),
          h('span', { class: 'vr-row__meta' },
            r.review_id ? idTag(r.review_id) : null,
            r.verification_id ? ['  · 验证 ', idTag(r.verification_id)] : null,
            axes ? '  · ' + axes : null,
            when ? '  · ' + when : null));
      }))));
    box.hidden = false;
  }
  // brief.next_actions + empty-project guard: DRAFT / BASELINED with no tasks and no Oracle is "not started", never "all clear".
  function renderNextActions(b, ps, tasks, oracles) {
    const box = $('dl-next');
    const actions = (Array.isArray(b.next_actions) ? b.next_actions : []).filter(isObj).map((a, index, all) => {
      const code = a.code ? String(a.code) : '';
      const failed = (Array.isArray(a.failed_cases) ? a.failed_cases : []).map(caseName).filter(Boolean);
      const failureText = pick(a.failure_summary, a.failure_class);
      return {
        code,
        summary: String(pick(a.summary, a.message, a.title, a.code, '下一步')),
        command: a.command,
        primary: index === 0 && all.length > 1,
        note: [a.note, a.hint, NEXT_ACTION_NOTES[code.toUpperCase()]].find((v) => typeof v === 'string' && v.trim()),
        extra: [
          refList(a),
          failed.length || failureText
            ? h('p', { class: 'guide__note' },
              failureText ? '失败摘要：' + showValue(failureText) : '失败用例：',
              failed.slice(0, 5).map((n) => [' ', h('span', { class: 'mono' }, n)]),
              failed.length > 5 ? ' 等 ' + failed.length + ' 项' : null)
            : null,
        ].filter(Boolean),
      };
    });
    const stateCode = String(ps.state || '').toUpperCase();
    const draft = stateCode === 'DRAFT';
    const unplanned = stateCode === 'BASELINED' && !tasks.length && !oracles.length;
    const notStarted = draft || unplanned;
    const localDone = ps.local_delivery_complete === true && !notStarted;
    const integration = isObj(b.local_delivery_summary) ? localIntegrationBlock(b.local_delivery_summary, ps) : null;
    if (!actions.length && !notStarted && !localDone) {
      if (integration) { fill(box, integration); box.hidden = false; } else { box.hidden = true; box.replaceChildren(); }
      return { notStarted };
    }
    if (localDone && !actions.length) { fill(box, localDoneBlock(b, ps, tasks), integration); box.hidden = false; return { notStarted }; }
    const steps = actions.length ? actions : [{
      code: draft ? 'BASELINE_CONFIRMATION_REQUIRED' : 'PLAN_COMMIT_REQUIRED',
      summary: draft ? '确认项目基线（先查看 baseline.confirm 的必填字段）' : '提交任务计划与 Oracle 验收依据（先查看 plan.commit 的必填字段）',
      command: "deliveryctl command.contract --payload '" + JSON.stringify({ command: draft ? 'baseline.confirm' : 'plan.commit' }) + "'",
    }];
    fill(box, localDone ? localDoneBlock(b, ps, tasks) : null, integration, guideBlock({
      tone: notStarted ? '' : localDone ? 'soft compact' : 'soft',
      eyebrow: notStarted ? 'Not Started · 尚未开始' : 'Next Actions · 下一步',
      title: draft ? '尚未确认项目基线' : unplanned ? '尚未建立任务计划与验收依据' : '建议的下一步',
      body: draft
        ? '项目仍是草案（DRAFT）：基线确认前不会提交计划或启动受管 Worker。“技术证据缺口 0 项”只表示尚未开始，不代表可以交付。'
        : unplanned
          ? '基线已确认，但账本中还没有任何任务与 Oracle。没有验收合同就没有可核对的证据——“技术证据缺口 0 项”不代表可以交付。'
          : '来自 project.brief 的 next_actions。',
      steps,
      foot: '控制台只提供复制，不会代为执行命令；请在终端以操作员身份运行。',
    }));
    box.hidden = false;
    return { notStarted };
  }
  const isFailedRecord = (v) => String(pick(v.status, v.outcome, '')).toUpperCase() === 'FAILED';
  function caseName(c) {
    if (!isObj(c)) return String(c);
    const name = pick(c.nodeid, c.name, c.case, c.test);
    return [c.classname, name].filter(Boolean).join('::') || JSON.stringify(c);
  }
  function renderFailedVerifications(b) {
    const pools = [];
    if (isObj(b.verified_evidence) && Array.isArray(b.verified_evidence.local_verifications)) pools.push(...b.verified_evidence.local_verifications);
    if (isObj(b.details) && Array.isArray(b.details.local_verifications)) pools.push(...b.details.local_verifications);
    const byKey = new Map();
    for (const v of pools) {
      if (!isObj(v) || !isFailedRecord(v)) continue;
      const key = String(pick(v.verification_id, v.evidence_ref, JSON.stringify(v)));
      byKey.set(key, { ...(byKey.get(key) || {}), ...v });
    }
    const failed = Array.from(byKey.values());
    $('vf-card').hidden = !failed.length;
    setText($('vf-count'), failed.length ? failed.length + ' 次失败' : '');
    const LIMIT = 40;
    const caseList = (label, list) => (list.length ? [
      h('p', { class: 'vfail__label' }, label + ' ', h('b', null, String(list.length))),
      h('ol', { class: 'cases' }, list.slice(0, LIMIT).map((c) => h('li', null, caseName(c))),
        list.length > LIMIT ? h('li', { class: 'cases__more' }, '另有 ' + (list.length - LIMIT) + ' 项，见下方结构化 JSON') : null),
    ] : null);
    fill($('vf-list'), failed.map((v) => {
      const cases = Array.isArray(v.failed_cases) ? v.failed_cases : [];
      const missing = Array.isArray(v.missing_required_cases) ? v.missing_required_cases : [];
      return h('li', { class: 'vfail' },
        h('div', { class: 'vfail__head' },
          h('span', { class: 'vfail__id' }, String(pick(v.verification_id, v.evidence_ref, '本地验证'))),
          h('span', { class: 'badge badge--alert' }, '失败 · FAILED'),
          v.failure_class ? h('span', { class: 'badge badge--outline' }, h('span', { class: 'code' }, v.failure_class)) : null),
        h('p', { class: 'vfail__meta' },
          v.test_task_id ? ['测试任务 ', h('span', { class: 'mono' }, v.test_task_id)] : null,
          v.develop_task_id ? ['  · 开发任务 ', h('span', { class: 'mono' }, v.develop_task_id)] : null,
          v.exit_code !== undefined && v.exit_code !== null ? ['  · 退出码 ', h('span', { class: 'mono' }, String(v.exit_code))] : null,
          v.combined_tree ? ['  · tree ', h('span', { class: 'mono', title: String(v.combined_tree) }, shortSha(v.combined_tree))] : null),
        commandText(v.command) ? [h('p', { class: 'vfail__label' }, '实际执行命令'), cmdBlock(v.command, '复制验证命令')] : null,
        caseList('失败用例', cases),
        caseList('缺失的必需用例', missing),
        !cases.length && !missing.length ? h('p', { class: 'note' }, '记录未携带失败用例名；详见结构化 JSON。') : null);
    }));
  }

  // ---------------------------------------------------------------- COCO_HOME · TCC policy · extra allowed paths (R69)
  // GET /api/home-paths reads the policy; POST /api/home-paths {action:'add'|'remove', path} edits the per-user allowlist.
  const homePaths = { data: null, error: null, loading: false, gen: 0, pending: '', confirm: '', confirmTimer: 0, fresh: '', feedbackSeq: 0 };
  const strList = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string' && x.trim() !== '') : []);
  // Lexical only (no filesystem access): collapse duplicate slashes, drop '.' segments and the trailing slash.
  const normPath = (p) => '/' + String(p).split('/').filter((s) => s && s !== '.').join('/');
  const pathCovers = (base, p) => {
    const b = normPath(base);
    const q = normPath(p);
    return b === '/' || q === b || q.startsWith(b + '/');
  };
  function normHomePaths(raw) {
    const r = unwrapResult(raw);
    const src = isObj(r.home_paths) ? r.home_paths : r;
    const str = (v) => (typeof v === 'string' && v.trim() !== '' ? v : '');
    return {
      current: str(src.current_home),
      tccRestricted: typeof src.tcc_restricted === 'boolean' ? src.tcc_restricted : undefined,
      allowedByPolicy: src.allowed_by_user_policy === true,
      tccRoot: str(src.tcc_root),
      tccRoots: strList(src.tcc_protected_roots),
      allowed: strList(src.allowed_paths),
      recommended: strList(src.recommended_paths),
      policyPath: str(src.policy_path) || str(src.allowed_paths_file),
      recoverable: src.recoverable_action,
      complete: 'current_home' in src,
    };
  }
  function homeVerdict(d) {
    if (!d) return 'unknown';
    if (d.tccRestricted === true) return 'alert';
    if (d.allowedByPolicy) return 'allowed';
    if (d.tccRestricted === false) return 'ok';
    return 'unknown';
  }
  const HOME_BADGES = {
    ok: ['安全路径', 'badge'],
    allowed: ['已由白名单放行', 'badge badge--bloom'],
    alert: ['受 macOS TCC 保护', 'badge badge--alert'],
    unknown: ['状态未知', 'badge badge--muted'],
  };
  function homeTccRoot(d) {
    if (!d) return '';
    if (d.tccRoot) return d.tccRoot;
    return d.current ? d.tccRoots.find((r) => pathCovers(r, d.current)) || '' : '';
  }
  // The user home is never accepted; derive it from the protected roots (~/Documents → ~) for early feedback only.
  const homeParents = (d) => (d ? d.tccRoots.map((r) => normPath(r).replace(/\/[^/]+$/, '') || '/') : []);

  // Validates the raw input verbatim: never trims, so control characters are rejected rather than stripped and
  // significant trailing spaces in directory names are preserved exactly as typed.
  function validateHomePath(raw) {
    const value = String(raw ?? '');
    if (!value.trim()) return { error: '请输入要放行的目录绝对路径。' };
    if (/[\u0000-\u001f\u007f]/.test(value)) return { error: '路径不能包含控制字符（含换行与制表符）。' };
    if (/^\s/.test(value)) return { error: '路径须以 / 开头，请删除开头的空白字符。' };
    if (value.startsWith('~')) return { error: '请将 ~ 展开为完整的绝对路径，例如 /Users/you/…' };
    if (!value.startsWith('/')) return { error: '须为绝对路径（以 / 开头），不支持相对路径。' };
    if (value.split('/').includes('..')) return { error: '路径不能包含 .. 段。' };
    const path = normPath(value);
    if (path === '/') return { error: '不能添加文件系统根目录 /。' };
    if (homeParents(homePaths.data).includes(path)) return { error: '不能添加用户主目录本身，请选择更具体的子目录。' };
    if (homePaths.data && homePaths.data.allowed.some((p) => normPath(p) === path)) {
      return { error: '该目录已在额外可用路径中，无需重复添加。', tone: 'warn' };
    }
    return { path };
  }
  function setHpFeedback(content, tone) {
    homePaths.feedbackSeq += 1;
    const el = $('hp-feedback');
    fill(el, content || '');
    if (tone) el.dataset.tone = tone; else delete el.dataset.tone;
  }
  function setHpError(error) {
    const d = errData(error);
    const code = d.code || (error && error.status ? 'HTTP ' + error.status : '');
    setHpFeedback([
      code ? h('span', { class: 'code' }, code) : null,
      d.message || (error && error.message) || '未知错误',
      typeof d.field_path === 'string' && d.field_path ? h('span', { class: 'hp__field mono' }, d.field_path) : null,
    ], 'error');
  }
  function markHpInvalid(on) {
    const input = $('hp-input');
    if (on) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
  }

  function renderHomePaths() {
    renderHomeStatus();
    renderHomeSummary();
    renderHomeList();
  }
  function renderHomeStatus() {
    const badge = $('hp-status');
    let label;
    let klass;
    if (homePaths.loading && !homePaths.data) [label, klass] = ['读取中', 'badge badge--muted'];
    else if (homePaths.error && !homePaths.data) [label, klass] = ['读取失败', 'badge badge--warn'];
    else [label, klass] = HOME_BADGES[homeVerdict(homePaths.data)];
    badge.className = klass;
    setText(badge, label);
    $('hp-refresh').disabled = homePaths.loading;
  }
  function renderHomeSummary() {
    const d = homePaths.data;
    const verdict = homeVerdict(d);
    const root = homeTccRoot(d);
    const cur = $('hp-current');
    setText(cur, d && d.current ? d.current : '—');
    cur.title = d && d.current ? d.current : '';
    cur.dataset.tone = d ? verdict : 'muted';

    const box = $('hp-verdict');
    const mono = (t) => h('span', { class: 'mono' }, t);
    let tone = verdict;
    let body;
    if (!d) {
      const error = homePaths.error;
      if (error) {
        tone = 'warn';
        const absent = error.status === 404;
        body = [h('p', null, absent
          ? '当前 coco-console 未提供 /api/home-paths 接口，请升级 deliveryd 与控制台后重新读取。'
          : error.status === 403 ? '需要本机会话授权后才能读取运行目录策略。' : ['无法读取运行目录策略：', errText(error), '。'])];
      } else {
        tone = 'muted';
        body = [h('p', null, homePaths.loading ? '正在读取运行目录策略…' : '尚未读取运行目录策略。')];
      }
    } else if (verdict === 'alert') {
      body = [
        h('p', null, h('b', null, '当前运行目录位于受保护目录 '), root ? mono(root) : null, h('b', null, ' 内。'),
          'CoCo 会以 ', h('span', { class: 'code' }, 'HOME_TCC_RESTRICTED'), ' 前置拒收，避免 launchd Runner 在后台静默卡死。可任选其一：'),
        h('ol', { class: 'hp__options' },
          h('li', null, '将 COCO_HOME 迁移到下方的推荐安全路径（无需加入白名单）；'),
          h('li', null, '确认后台 Runner 已在“系统设置 › 隐私与安全性”获得访问授权后，把该目录加入额外可用路径。')),
        d.current ? h('div', { class: 'hp__actions' },
          h('button', { class: 'btn btn--small', type: 'button', 'data-hp-fill': d.current, 'aria-label': '把当前 COCO_HOME 填入添加表单：' + d.current }, '填入当前目录')) : null,
      ];
    } else if (verdict === 'allowed') {
      const match = d.allowed.find((p) => d.current && pathCovers(p, d.current));
      body = [h('p', null, h('b', null, '当前运行目录位于受保护目录 '), root ? mono(root) : null, h('b', null, ' 内，'),
        '已由额外可用路径 ', match ? mono(match) : '白名单', ' 放行。白名单不授予系统权限，请确认后台 Runner 已获 macOS 访问授权。')];
    } else if (verdict === 'ok') {
      body = [h('p', null, h('b', null, '当前运行目录不在 macOS TCC 受保护目录内。'), 'CoCo 不做前置拦截，也无需加入白名单。')];
    } else {
      body = [h('p', null, '暂无可信的路径安全读数，不做推算。')];
    }
    const recoverable = d ? (typeof d.recoverable === 'string' ? d.recoverable.trim()
      : isObj(d.recoverable) ? pick(d.recoverable.summary, d.recoverable.message, d.recoverable.hint) : '') : '';
    const recoverCommand = d && isObj(d.recoverable) ? cmdBlock(d.recoverable.command, '复制恢复命令') : null;
    if (recoverable || recoverCommand) {
      body.push(h('div', { class: 'hp__recover' },
        h('span', { class: 'hp__recover-label' }, 'recoverable_action'), recoverable || null, recoverCommand));
    }
    box.dataset.tone = tone;
    fill(box, body);

    const roots = $('hp-tcc');
    fill(roots, d && d.tccRoots.length
      ? d.tccRoots.map((r) => {
        const hit = root && normPath(r) === normPath(root);
        return h('li', { class: cls(hit && (verdict === 'allowed' ? 'is-allowed' : verdict === 'alert' && 'is-hit')), title: hit ? '当前 COCO_HOME 位于此目录内' : null }, r);
      })
      : h('li', { class: 'none' }, d ? '无（非 macOS 或未检测到受保护目录）' : '—'));

    const recs = $('hp-recommended');
    fill(recs, d && d.recommended.length
      ? d.recommended.map((p) => h('li', { class: 'hp__rec' },
        d.current && normPath(p) === normPath(d.current) ? h('span', { class: 'badge hp__rec-tag' }, '当前') : null,
        h('code', { class: 'hp__rec-text' }, p),
        h('button', { class: 'cmd__copy', type: 'button', 'data-copy': p, 'aria-label': '复制推荐路径 ' + p }, '复制')))
      : h('li', { class: 'none' }, d ? '服务端未提供推荐路径' : '—'));

    const policy = $('hp-policy');
    setText(policy, d && d.policyPath ? d.policyPath : '—');
    policy.title = d && d.policyPath ? d.policyPath : '';
  }
  function renderHomeList() {
    const d = homePaths.data;
    const list = $('hp-list');
    const focused = document.activeElement && list.contains(document.activeElement)
      ? document.activeElement.getAttribute('data-hp-remove') : null;
    setText($('hp-count'), d && d.allowed.length ? d.allowed.length + ' 条' : '');
    if (!d) {
      fill(list, h('li', { class: 'hp__empty' }, homePaths.loading ? '正在读取额外可用路径…' : '读取策略后可在此管理额外可用路径。'));
      return;
    }
    if (!d.allowed.length) {
      fill(list, h('li', { class: 'hp__empty' },
        h('strong', null, '尚未添加额外可用路径'),
        h('span', null, '默认只接受不在 TCC 受保护目录内的 COCO_HOME；需要时在下方添加目录。')));
      return;
    }
    fill(list, d.allowed.map((p) => {
      const pending = homePaths.pending === 'remove:' + p;
      const confirming = homePaths.confirm === p && !pending;
      const coversHome = Boolean(d.current) && pathCovers(p, d.current);
      return h('li', { class: cls('hp__item', pending && 'is-pending', confirming && 'is-confirm', homePaths.fresh && normPath(homePaths.fresh) === normPath(p) && 'is-new') },
        h('span', { class: 'hp__item-path', title: p }, p),
        coversHome ? h('span', { class: 'hp__item-meta' }, h('span', { class: 'badge badge--bloom' }, '覆盖当前 COCO_HOME')) : null,
        h('button', {
          class: cls('btn btn--small', confirming ? 'btn--alert' : 'btn--ghost'), type: 'button', 'data-hp-remove': p,
          disabled: Boolean(homePaths.pending),
          'aria-label': (confirming ? '确认移除额外可用路径 ' : '移除额外可用路径 ') + p,
        }, confirming ? '确认移除' : '移除'));
    }));
    if (focused) {
      const again = list.querySelector('[data-hp-remove="' + CSS.escape(focused) + '"]');
      if (again) again.focus();
    }
  }

  async function loadHomePaths({ quiet = false } = {}) {
    const gen = ++homePaths.gen;
    homePaths.loading = true;
    if (!quiet) renderHomePaths();
    try {
      const raw = await api('GET', '/api/home-paths');
      if (gen !== homePaths.gen) return false;
      homePaths.data = normHomePaths(raw);
      homePaths.error = null;
      return true;
    } catch (error) {
      if (gen !== homePaths.gen) return false;
      homePaths.error = error;
      if (homePaths.data && !quiet) setHpFeedback(['刷新失败，以下为上次读数：', errText(error)], 'warn');
      return false;
    } finally {
      if (gen === homePaths.gen) {
        homePaths.loading = false;
        renderHomePaths();
      }
    }
  }
  function clearHomeConfirm() {
    clearTimeout(homePaths.confirmTimer);
    if (!homePaths.confirm) return;
    homePaths.confirm = '';
    renderHomeList();
  }
  async function mutateHomePaths(action, path) {
    if (homePaths.pending) return;
    clearTimeout(homePaths.confirmTimer);
    homePaths.confirm = '';
    homePaths.pending = action + ':' + path;
    homePaths.gen += 1; // drop any in-flight GET that predates this write…
    homePaths.loading = false; // …and release its loading flag, since its finally block will no longer reset it
    const addBtn = $('hp-add');
    if (action === 'add') busy(addBtn, true);
    renderHomeList();
    setHpFeedback(action === 'add' ? '正在写入白名单策略文件…' : '正在从白名单移除…');
    const removedIndex = homePaths.data ? homePaths.data.allowed.indexOf(path) : -1;
    let ok = false;
    try {
      const raw = await api('POST', '/api/home-paths', { request_id: newId('console-home-' + action), action, path });
      const next = normHomePaths(raw);
      if (next.complete) homePaths.data = next;
      else if (homePaths.data && Array.isArray(unwrapResult(raw).allowed_paths)) homePaths.data = { ...homePaths.data, allowed: next.allowed };
      homePaths.error = null;
      ok = true;
      if (action === 'add') {
        $('hp-input').value = '';
        markHpInvalid(false);
        homePaths.fresh = path;
        setTimeout(() => { if (homePaths.fresh === path) homePaths.fresh = ''; }, 1500);
        setHpFeedback(['已添加 ', h('span', { class: 'mono' }, path), ' · 已持久写入策略文件。'], 'ok');
      } else {
        setHpFeedback(['已移除 ', h('span', { class: 'mono' }, path), '。'], 'ok');
      }
    } catch (error) {
      if (error.status === 403) { requireAuth(); setHpFeedback('需要本机会话授权后才能修改额外可用路径。', 'error'); }
      else {
        if (action === 'add' && (error.status === 400 || errData(error).code === 'INPUT_INVALID')) markHpInvalid(true);
        setHpError(error);
      }
    } finally {
      homePaths.pending = '';
      if (action === 'add') busy(addBtn, false);
      renderHomePaths();
    }
    if (ok) {
      if (action === 'remove') {
        const buttons = $('hp-list').querySelectorAll('[data-hp-remove]');
        const target = buttons[Math.min(Math.max(removedIndex, 0), buttons.length - 1)];
        (target || $('hp-input')).focus();
      }
      loadHomePaths({ quiet: true }); // re-read the persisted policy so the view mirrors disk, not the echo
    } else if (action === 'add') {
      $('hp-input').focus();
    }
  }
  function requestHomeRemove(path) {
    if (homePaths.pending) return;
    if (homePaths.confirm === path) { mutateHomePaths('remove', path); return; }
    clearTimeout(homePaths.confirmTimer);
    homePaths.confirm = path;
    renderHomeList();
    const d = homePaths.data;
    const guarding = d && d.allowedByPolicy && d.current && pathCovers(path, d.current)
      && !d.allowed.some((p) => p !== path && pathCovers(p, d.current));
    setHpFeedback(guarding
      ? '移除后当前 COCO_HOME 将重新受 TCC 前置拦截（HOME_TCC_RESTRICTED）。再次点击“确认移除”继续，Esc 取消。'
      : '再次点击“确认移除”从白名单删除该目录，Esc 取消。', 'warn');
    const promptSeq = homePaths.feedbackSeq;
    homePaths.confirmTimer = setTimeout(() => {
      if (homePaths.confirm !== path) return;
      clearHomeConfirm();
      if (homePaths.feedbackSeq === promptSeq) setHpFeedback(''); // never erase newer status or error feedback
    }, 5000);
  }

  $('hp-form').addEventListener('submit', (e) => {
    e.preventDefault();
    if (homePaths.pending) return;
    clearHomeConfirm();
    const check = validateHomePath($('hp-input').value);
    if (check.error) {
      markHpInvalid(true);
      setHpFeedback(check.error, check.tone || 'error');
      $('hp-input').focus();
      return;
    }
    markHpInvalid(false);
    mutateHomePaths('add', check.path);
  });
  $('hp-input').addEventListener('input', () => {
    clearHomeConfirm();
    if ($('hp-input').getAttribute('aria-invalid') !== 'true') return;
    markHpInvalid(false);
    setHpFeedback('');
  });
  $('hp-list').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-hp-remove]');
    if (btn) requestHomeRemove(btn.getAttribute('data-hp-remove'));
  });
  // Document-level so Escape cancels an armed removal even after focus has left the list.
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && homePaths.confirm) { e.preventDefault(); clearHomeConfirm(); setHpFeedback('已取消移除。'); }
  });
  $('hp-verdict').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-hp-fill]');
    if (!btn) return;
    clearHomeConfirm();
    const input = $('hp-input');
    input.value = btn.getAttribute('data-hp-fill');
    markHpInvalid(false);
    setHpFeedback('已填入当前 COCO_HOME；也可改为其上级目录以覆盖更多运行目录。确认后点击“添加可用路径”。');
    input.focus();
    input.select();
  });
  $('hp-refresh').addEventListener('click', async () => {
    const btn = $('hp-refresh');
    clearHomeConfirm();
    busy(btn, true);
    setHpFeedback('');
    await loadHomePaths();
    busy(btn, false);
    btn.disabled = homePaths.loading;
  });

  // ---------------------------------------------------------------- tabs & URL
  function syncUrl() {
    const url = new URL(location.href);
    if (state.projectId) url.searchParams.set('project_id', state.projectId); else url.searchParams.delete('project_id');
    url.hash = state.tab === 'delivery' ? 'delivery' : '';
    history.replaceState(null, '', url.pathname + url.search + url.hash);
  }
  function selectTab(name, focus) {
    state.tab = name;
    for (const [tabId, paneId, key] of [['tab-resources', 'pane-resources', 'resources'], ['tab-delivery', 'pane-delivery', 'delivery']]) {
      const on = key === name;
      const tab = $(tabId);
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1;
      $(paneId).hidden = !on;
      if (on && focus) tab.focus();
    }
    syncUrl();
  }
  $('tab-resources').addEventListener('click', () => selectTab('resources'));
  $('tab-delivery').addEventListener('click', () => selectTab('delivery'));
  document.querySelector('.tabs').addEventListener('keydown', (e) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    const next = e.key === 'Home' ? 'resources' : e.key === 'End' ? 'delivery' : state.tab === 'resources' ? 'delivery' : 'resources';
    selectTab(next, true);
  });

  // ---------------------------------------------------------------- wiring
  $('pool-body').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-edit]');
    if (!btn) return;
    state.editGroup = btn.getAttribute('data-edit');
    renderPool();
    renderEditor();
    $('ed-group').focus();
  });
  $('profile-body').addEventListener('click', (e) => {
    const sw = e.target.closest('[data-option]');
    if (!sw) return;
    const id = sw.getAttribute('data-option');
    const o = state.options.find((x) => x.id === id);
    if (!o) return;
    const current = state.staged.options[id] ? state.staged.options[id].enabled : o.enabled;
    const next = !current;
    if (next === o.enabled) delete state.staged.options[id]; else state.staged.options[id] = { enabled: next };
    afterStageChange();
    const again = $('profile-body').querySelector('[data-option="' + CSS.escape(id) + '"]');
    if (again) again.focus();
    setEdStatus((next ? '已暂存启用 ' : '已暂存停用 ') + optionTitle(o) + '（' + shortId(id) + '），请在右侧预览差异后应用。');
  });
  $('ed-group').addEventListener('change', (e) => { state.editGroup = e.target.value; renderPool(); renderEditor(); });
  $('ed-enabled').addEventListener('change', stageFromEditor);
  $('ed-max').addEventListener('input', stageFromEditor);
  $('ed-reserve').addEventListener('input', stageFromEditor);
  $('ed-form').addEventListener('submit', (e) => { e.preventDefault(); runDryRun(); });
  $('ed-dryrun').addEventListener('click', runDryRun);
  $('ed-apply').addEventListener('click', runApply);
  $('ed-reset').addEventListener('click', () => {
    state.staged = { groups: {}, options: {} };
    state.baseRevision = null;
    state.conflict = null;
    $('cf-panel').hidden = true;
    afterStageChange();
    renderEditor();
    setEdStatus('暂存已清除。');
  });
  $('cf-reload').addEventListener('click', async () => {
    const btn = $('cf-reload');
    busy(btn, true);
    const ok = await loadSnapshot({ restart: false });
    busy(btn, false);
    if (!ok) {
      setEdStatus('重读最新配置失败，冲突面板已保留，请检查控制台连接后重试。', 'error');
      return;
    }
    rebaseStaged();
    state.conflict = null;
    $('cf-panel').hidden = true;
    invalidateDry();
    renderPool();
    renderProfiles();
    renderEditor();
    setEdStatus('已重读最新修订 ' + shortRev(currentRevision()) + '。' + (hasStaged() ? '保留的暂存意图需重新预览差异。' : '与最新配置相同的暂存已清除。'));
    $('ed-dryrun').focus();
  });
  $('rp-form').addEventListener('submit', runRoutePreview);
  $('rp-project').addEventListener('change', (e) => { state.routeForm.project = e.target.value; });
  $('rp-role').addEventListener('change', (e) => { state.routeForm.role = e.target.value; });
  $('rp-groups').addEventListener('change', () => {
    state.routeForm.groups = Array.from($('rp-groups').querySelectorAll('input:checked')).map((i) => i.value);
  });
  $('dp-confirm').addEventListener('change', syncDispatchButton);
  $('dp-submit').addEventListener('click', runDispatch);
  $('dl-project').addEventListener('change', (e) => {
    stopLoops();
    clearTimeout(refreshTimer);
    state.projectId = e.target.value;
    state.autoProjectChosen = true;
    state.brief = null;
    syncUrl();
    renderBrief();
    loadSnapshot({ restart: true });
  });
  $('demo-external').addEventListener('click', () => { if (DEMO) Demo.externalEdit(); });

  window.addEventListener('pagehide', stopLoops);
  window.addEventListener('pageshow', (e) => { if (e.persisted) loadSnapshot({ restart: true }); });

  // ---------------------------------------------------------------- offline demo backend (?demo=1)
  const Demo = (() => {
    if (!DEMO) return { handle() { throw new Error('demo disabled'); }, externalEdit() {} };
    const now = Date.now();
    const iso = (secondsAgo) => new Date(now - secondsAgo * 1000).toISOString();
    const SHA = '7c41e9a02f5bd8836e1c94d0b7a25f3e61c0d8a4';
    const d = {
      cursor: 4182,
      groups: {
        'gemini-sub': { label: 'Google 订阅 · agy', enabled: true, maxConcurrent: 4, hostReserve: 1,
          observation: { freshness: 'fresh', quota_source: 'agy statusline', remaining: '62% · 窗口 5h', observed_at: iso(38) } },
        'codex-pro': { label: 'ChatGPT Pro · Codex CLI', enabled: true, maxConcurrent: 4, hostReserve: 1,
          observation: { freshness: 'stale', quota_source: 'codex app-server', remaining: null, observed_at: iso(1260) } },
        'claude-agy': { label: 'Claude · agy', enabled: true, maxConcurrent: 2, hostReserve: 0,
          observation: { freshness: 'unknown', quota_source: 'unknown', remaining: null } },
        'studio-omlx': { label: 'Mac Studio · oMLX 端点', enabled: false, maxConcurrent: 2, hostReserve: 0,
          observation: { freshness: 'fresh', quota_source: 'local measurement', remaining: '队列 0 · 统一内存 41%', observed_at: iso(12) } },
      },
      options: [
        { option_id: 'agy/gemini-4-carbon/xhigh', config_group: 'gemini-sub', harness: 'agy native', model: 'Gemini 4 Carbon', effort: 'xhigh', roles: ['leader'], enabled: true },
        { option_id: 'agy/gemini-4-neon/xhigh', config_group: 'gemini-sub', harness: 'agy native', model: 'Gemini 4 Neon', effort: 'xhigh', roles: ['develop', 'test'], enabled: true },
        { option_id: 'agy/gemini-4-neon/high', config_group: 'gemini-sub', harness: 'agy native', model: 'Gemini 4 Neon', effort: 'high', roles: ['review', 'visual_review'], enabled: true },
        { option_id: 'agy/claude-opus-5-5/high', config_group: 'claude-agy', harness: 'agy native', model: 'Claude Opus 5.5', effort: 'high', roles: ['develop', 'design', 'visual_review'], enabled: true },
        { option_id: 'codex/gpt-6.2-sol/high', config_group: 'codex-pro', harness: 'codex exec', model: 'GPT-6.2-Sol', effort: 'high', roles: ['develop', 'test'], enabled: true },
        { option_id: 'codex/gpt-6-astra/medium', config_group: 'codex-pro', harness: 'codex exec', model: 'GPT-6 Astra', effort: 'medium', roles: ['develop', 'review', 'test'], enabled: true },
        { option_id: 'dsh/omlx-coder/local', config_group: 'studio-omlx', harness: 'DSH headless', model: 'DSH → oMLX', effort: 'local', roles: ['support', 'test'], enabled: true },
      ],
      attempts: [],
      projects: [
        { project_id: 'coco-m3', name: 'CoCo M3 · 资源与交付工作台', state: 'RUNNING' },
        { project_id: 'alpha', name: 'Alpha · 事件去重', state: 'DRAFT' },
        { project_id: 'beta', name: 'Beta · 日志归档', state: 'BASELINED' },
      ],
      externalDiff: null,
      lastExpected: null,
    };
    const optionById = (id) => d.options.find((o) => o.option_id === id);
    // Mirror resources.infer_model_family for the demo's display model names.
    function familyOf(model, harness) {
      const m = String(model || '').toLowerCase();
      if (/claude|opus|sonnet|haiku/.test(m)) return 'claude';
      if (/gemini/.test(m)) return 'gemini';
      if (/gpt|codex|\bo[134]\b/.test(m)) return 'gpt';
      if (/deepseek/.test(m)) return 'deepseek';
      if (/qwen/.test(m)) return 'qwen';
      return /^agy/.test(String(harness || '')) && !m ? 'gemini' : 'other';
    }
    function fnv(str, seed) {
      let x = seed >>> 0;
      for (let i = 0; i < str.length; i += 1) { x ^= str.charCodeAt(i); x = Math.imul(x, 16777619) >>> 0; }
      return x.toString(16).padStart(8, '0');
    }
    function revision() {
      const body = JSON.stringify({ g: Object.entries(d.groups).map(([k, g]) => [k, g.enabled, g.maxConcurrent, g.hostReserve]), o: d.options.map((o) => [o.option_id, o.enabled]) });
      return 'sha256:' + fnv(body, 2166136261) + fnv(body, 3735928559) + fnv(body, 1103515245) + fnv(body, 2654435761);
    }
    const REV0 = 'sha256:5d1e08c4a9f27b3e0c6d4f8a1b2e9c7d';
    const attempt = (id, project, task, st, optionId, rev, secondsAgo) => {
      const o = optionById(optionId);
      return { attempt_id: id, project_id: project, task_id: task, state: st, option_id: optionId, config_group: o.config_group,
        option: { option_id: optionId, model: o.model, effort: o.effort, harness: o.harness, config_group: o.config_group },
        configuration_revision: rev, started_at: iso(secondsAgo) };
    };
    const rev1 = revision();
    d.attempts.push(
      attempt('att-7f3a91', 'coco-m3', 'r10-backend', 'RUNNING', 'codex/gpt-6.2-sol/high', REV0, 1420),
      attempt('att-52c0de', 'coco-m3', 'r10-console', 'RUNNING', 'agy/claude-opus-5-5/high', rev1, 610),
      attempt('att-19b4e2', 'coco-m3', 'r9-brief', 'RUNNING', 'agy/gemini-4-neon/xhigh', rev1, 880),
      attempt('att-a0d77c', 'alpha', 'scan-docs', 'STARTING', 'agy/gemini-4-neon/xhigh', rev1, 9),
      attempt('att-e61b05', 'coco-m3', 'r10-oracle-review', 'RESERVED', 'codex/gpt-6-astra/medium', rev1, 4),
      attempt('att-c3e810', 'coco-m3', 'review-r10-backend', 'QUEUED', 'agy/gemini-4-neon/high', rev1, 120),
    );
    const clone = (v) => JSON.parse(JSON.stringify(v));
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

    function groupsView() {
      const out = {};
      for (const [name, g] of Object.entries(d.groups)) {
        const mine = d.attempts.filter((a) => a.config_group === name);
        const count = (states) => mine.filter((a) => states.includes(a.state)).length;
        const reserved = count(['RESERVED']);
        const confirmed = count(['RUNNING', 'WAITING_INPUT', 'CANCEL_REQUESTED']);
        const unknown = count(['STARTING', 'SUSPECT', 'LOST']);
        const effective = g.enabled ? Math.max(0, g.maxConcurrent - g.hostReserve) : 0;
        out[name] = {
          label: g.label, enabled: g.enabled, maxConcurrent: g.maxConcurrent, hostReserve: g.hostReserve,
          effective_cap: effective, reserved, confirmed_active: confirmed, unknown_active: unknown, queued: count(['QUEUED']),
          available_for_admission: Math.max(0, effective - reserved - confirmed - unknown),
          observation: clone(g.observation),
        };
      }
      return out;
    }
    function availabilityOf(o) {
      const g = d.groups[o.config_group];
      if (!g.enabled) return { availability: 'UNAVAILABLE', basis: 'GROUP_DISABLED' };
      if (!o.enabled) return { availability: 'UNAVAILABLE', basis: 'DISABLED' };
      if (g.observation.freshness === 'unknown') return { availability: 'UNKNOWN', basis: 'NO_POSITIVE_SIGNAL' };
      return { availability: 'EXPECTED_AVAILABLE', basis: 'HOST_EXPOSED' };
    }
    // Mirror resources.overview: model / effort / harness live under `entry`.
    function optionView(o) {
      const a = availabilityOf(o);
      const available = a.availability === 'EXPECTED_AVAILABLE';
      return { option_id: o.option_id, config_group: o.config_group, roles: o.roles.slice(), model_family: familyOf(o.model, o.harness),
        entry: { model: o.model, effort: o.effort, harness: o.harness }, enabled: o.enabled,
        group_enabled: d.groups[o.config_group].enabled, ...a, available, reasons: available ? [] : [a.basis] };
    }
    function overview() {
      return {
        configuration_revision: revision(), source_schema: 1, loaded: true,
        groups: groupsView(), options: d.options.map(optionView),
        active_attempts: clone(d.attempts.filter((a) => ACTIVE_STATES.has(a.state))),
        queued_attempts: clone(d.attempts.filter((a) => a.state === 'QUEUED')),
        projects: clone(d.projects), latest_cursor: d.cursor, route_preview: null,
      };
    }
    // Mirror project.brief.visual_review_summary slot fields: derived live from the demo pool, so toggling an
    // option or group in 模型档位 flips the card between 已就绪 / 已配置未探活 / 未配置・手工降级.
    function visualSlot() {
      const gv = groupsView();
      const configured_candidates = d.options.filter((o) => o.roles.includes('visual_review')).map((o) => {
        const cap = gv[o.config_group];
        const hasCapacity = Boolean(cap && cap.available_for_admission > 0);
        return {
          option_id: o.option_id, model: o.model, effort: o.effort, harness: o.harness,
          model_family: familyOf(o.model, o.harness),
          available: availabilityOf(o).availability === 'EXPECTED_AVAILABLE' && hasCapacity,
        };
      });
      return {
        slot_configured: configured_candidates.length > 0,
        slot_available: configured_candidates.some((c) => c.available),
        configured_candidates,
      };
    }
    const VR_AUTHORS = { author_models: ['Claude Opus 5.5', 'GPT-6.2-Sol'], author_families: ['claude', 'gpt'] };
    const VISUAL_REVIEWS = [
      { review_id: 'vr-r10-console-01', verification_id: 'lv-r10-console-01', run_id: 'run-m3-r10', combined_tree: '5b0e7d21c94f3a68e1d2b7c05f9a4e3d16c8b2f0',
        verdict: 'NEEDS_POLISH', ergonomics_passed: false, aesthetics_passed: true,
        summary: '首轮截图中路由预演表单在 800px 以下换行错位，键盘焦点顺序与视觉顺序不一致。',
        findings: ['路由预演表单在 800px 断点下「执行角色」与「任务 ID」两列错位，标签与输入框未对齐。', 'Tab 焦点在「差异预览」与「原子应用」之间跳回页首，与视觉阅读顺序不一致。'],
        review_source: 'leader_manual', independent_readonly: false, reviewer_id: 'leader',
        reviewer_model: null, reviewer_family: null, reviewer_harness: null, reviewer_effort: null,
        ...VR_AUTHORS, same_family_warning: false, evidence_ref: null, recorded_at: Math.round(now / 1000) - 7260 },
      { review_id: 'vr-r10-console-02', verification_id: 'lv-r10-console-02', run_id: 'run-m3-r10', combined_tree: 'a41f6c09e2d87b35c0f1e9a4d6b2c87e53f0a19d',
        verdict: 'NEEDS_POLISH', ergonomics_passed: true, aesthetics_passed: false,
        summary: '布局与交互已达标：断点、焦点顺序与触控尺寸均通过；色彩层级与排版节奏仍有三处打磨项，修正后可重新派发复核。',
        findings: [
          '「在飞与排队」中冻结标签与执行状态徽章同为高饱和深底，扫读时主次难分；建议降低 frozen-tag 的对比度。',
          '1180px 断点下遥测条后两格数值字号回落为 18px，与前三格基线不齐，读数节奏被打断。',
          '「需要人的决定」卡片内左侧墨色描边与顶部亮黄色条同时出现，强调信号重复，视觉重心偏左。',
        ],
        review_source: 'managed_slot', independent_readonly: true, reviewer_id: 'visual-slot',
        reviewer_model: 'Gemini 4 Neon', reviewer_family: 'gemini', reviewer_harness: 'agy native', reviewer_effort: 'high',
        option_id: 'agy/gemini-4-neon/high', attempt_id: 'att-vr-6d20f1', dispatch_id: 'dsp-vr-91ac3e',
        ...VR_AUTHORS, same_family_warning: false, evidence_ref: 'obj:sha256:c84e1f07b2d9', recorded_at: Math.round(now / 1000) - 540 },
    ];
    const VR_LATEST = VISUAL_REVIEWS[VISUAL_REVIEWS.length - 1];
    function brief(pid) {
      const mine = d.attempts.filter((a) => a.project_id === pid);
      const resource = { quota_source: 'unknown', active_attempts: mine.filter((a) => ACTIVE_STATES.has(a.state)).length,
        queued_attempts: mine.filter((a) => a.state === 'QUEUED').length, configuration_revision: revision() };
      const slot = visualSlot();
      const noVisual = { visual_review_summary: { required: false, verification_id: null, latest_review: null, current_verification_approved: false,
        ...slot, latest_review_source: null, independent_readonly: null, reviewer_provenance: null, author_provenance: null } };
      if (pid === 'coco-m3') {
        const tasks = [
          { task_id: 'r10-oracle', role: 'test', state: 'DONE', deliver_to: 'pr', completion_tier: 'local', delivery_outcome: 'local_verified_remote_target_pending' },
          { task_id: 'r9-oracle', role: 'test', state: 'DONE', deliver_to: 'pr', completion_tier: 'local', delivery_outcome: 'local_verified_remote_target_pending' },
          { task_id: 'r8-intents', role: 'develop', state: 'OUTPUT_READY', deliver_to: 'pr' },
          ...mine.map((a) => ({ task_id: a.task_id, role: a.task_id.startsWith('review') ? 'review' : 'develop', state: a.state === 'RESERVED' || a.state === 'STARTING' ? 'RUNNING' : a.state, deliver_to: 'pr' })),
        ];
        const counts = {};
        tasks.forEach((t) => { counts[t.state] = (counts[t.state] || 0) + 1; });
        const b = {
          project_summary: { project_id: 'coco-m3', name: 'CoCo M3 · 资源与交付工作台', state: 'RUNNING',
            goal: '热更新资源配置、零占额路由预演与本机回环资源工作台控制台（COCO-BETA-R10），并交付 R8/R9 意图 API 与交付简报。',
            baseline_confirmed: true, baseline_ref: 'obj:sha256:4be1c07d', deliver_to: 'pr', run_id: 'run-m3-r10', target_branch: 'feature/controller-v1' },
          oracles: [
            { oracle_id: 'oracle-r10-backend', state: 'accepted', task_id: 'r10-backend', revision: 3 },
            { oracle_id: 'oracle-r10-console', state: 'accepted', task_id: 'r10-console', revision: 2 },
            { oracle_id: 'oracle-r9-brief', state: 'draft', task_id: 'r9-brief', revision: 1 },
          ],
          task_counts: counts,
          tasks,
          verified_evidence: [
            { kind: 'local_verification', verification_id: 'lv-r10-oracle-01', task_id: 'r10-oracle', delivery_outcome: 'local_verified_remote_target_pending', evidence_ref: 'obj:sha256:91c2a6e0' },
            { kind: 'local_review', review_id: 'rev-r8-core-01', task_id: 'r8-intents', outcome: 'PASS', target_sha: SHA, evidence_ref: 'obj:sha256:2fd09b11' },
          ],
          evidence_gaps: [
            { code: 'TASK_AWAITING_VERIFICATION', task_id: 'r8-intents', message: '输出已就绪，尚无绑定候选 SHA 的独立测试回执；开发者自测不计入。' },
            { code: 'LOCAL_VERIFIED_REMOTE_PENDING', task_id: 'r10-oracle', message: '本地组合验证通过；交付目标为 PR，远端合并尚未发生。' },
            { code: 'CROSS_REVIEW_PENDING', target_sha: SHA, scope_label: 'ui', message: 'Claude 作者范围 ui 与混合范围 shared 尚缺 GPT-6 Astra medium / Gemini 4 Neon high 的只读审查回执。' },
            { code: 'DRAFT_ORACLE_UNREVIEWED', oracle_id: 'oracle-r9-brief', message: 'R9 简报 Oracle 仍是草案，Develop 暂不能以其为验收合同。' },
          ],
          pending_decisions: [
            { code: 'ORACLE_LEADER_REVIEW_REQUIRED', oracle_id: 'oracle-r9-brief', message: '是否接受 R9 简报 Oracle v1？它决定 evidence_gaps 与 pending_decisions 的分类口径。' },
            { code: 'CANDIDATE_HUMAN_ACCEPTANCE_REQUIRED', target_sha: SHA, message: 'R10 Oracle 候选已本地验证。是否接受该冻结候选并推进到标准 PR？' },
          ],
          resource_summary: resource,
          cross_review_summary: { target_sha: SHA, status: 'review_pending', covered_scopes: ['core'], pending_scopes: ['ui', 'shared'] },
          visual_review_summary: {
            required: true, verification_id: VR_LATEST.verification_id, latest_review: clone(VR_LATEST), current_verification_approved: false,
            ...slot,
            latest_review_source: VR_LATEST.review_source, independent_readonly: VR_LATEST.independent_readonly,
            reviewer_provenance: { reviewer_id: VR_LATEST.reviewer_id, reviewer_model: VR_LATEST.reviewer_model, reviewer_family: VR_LATEST.reviewer_family,
              reviewer_harness: VR_LATEST.reviewer_harness, reviewer_effort: VR_LATEST.reviewer_effort, option_id: VR_LATEST.option_id },
            author_provenance: { author_models: VR_LATEST.author_models.slice(), author_families: VR_LATEST.author_families.slice(),
              same_family_warning: VR_LATEST.same_family_warning },
          },
          next_actions: [
            { code: 'RETRY_FAILED_VERIFICATION', summary: 'r9-brief 当前 attempt 的本地验证 FAILED（2 项失败用例），请先 task.retry 重新派发 Develop',
              command: "deliveryctl task.retry --payload '{\"scope_id\":\"coco-m3\",\"run_id\":\"run-m3-r10\",\"request_id\":\"retry-1\",\"task_id\":\"r9-brief\",\"expected_revision\":4,\"reason\":\"local verification FAILED: test_count_gaps_excludes_decisions\"}'",
              task_id: 'r9-brief', verification_id: 'lv-r9-brief-02',
              failed_cases: ['tests/test_brief_contract.py::test_count_gaps_excludes_decisions', 'tests/test_brief_contract.py::test_count_markdown_warns_empty_project'] },
            { code: 'REVIEW_ORACLE', summary: '存在 1 项草稿 Oracle 等待 Leader 审阅，请执行 oracle.review',
              command: "deliveryctl oracle.review --payload '{\"scope_id\":\"coco-m3\",\"run_id\":\"run-m3-r10\",\"request_id\":\"oracle-review-1\",\"oracle_id\":\"oracle-r9-brief\",\"expected_revision\":1,\"review_ref\":\"<review-object-ref>\",\"outcome\":\"accepted\"}'",
              oracle_id: 'oracle-r9-brief' },
          ],
          details: {
            local_verifications: [
              { verification_id: 'lv-r9-brief-02', status: 'FAILED', failure_class: 'VERIFICATION_TESTS_FAILED', exit_code: 1,
                test_task_id: 'r9-oracle', develop_task_id: 'r9-brief', combined_tree: '3f9c2b7e41d08a65c1e2f7d94b0a6e3c58d1f2a7',
                command: ['python', '-m', 'pytest', '-q', 'tests/test_brief_contract.py', '--junitxml=.coco/junit.xml'],
                failed_cases: ['tests/test_brief_contract.py::test_count_gaps_excludes_decisions', 'tests/test_brief_contract.py::test_count_markdown_warns_empty_project'],
                missing_required_cases: [] },
            ],
            visual_reviews: clone(VISUAL_REVIEWS),
          },
        };
        b.markdown = [
          '# CoCo M3 · 资源与交付工作台', '', '状态：运行中 · 基线已确认 · 交付目标：标准 PR', '',
          '## 已验证', '- r10-oracle 本地组合验证通过（lv-r10-oracle-01），远端目标待交付', '- r8-intents core 范围获 Gemini 4 Neon high 只读审查 PASS', '',
          '## 技术证据缺口', ...b.evidence_gaps.map((g) => '- ' + g.code + '：' + g.message), '',
          '## 需要人的决定', ...b.pending_decisions.map((p) => '- ' + p.code + '：' + p.message), '',
          '## 资源', '- 额度来源：未知（无实测来源，不做推算）', '- 在飞 ' + resource.active_attempts + ' · 排队 ' + resource.queued_attempts, '',
          '## 独立视觉审美复核', '- 最新判定：NEEDS_POLISH（人体工学通过 · 视觉审美未通过），独立只读槽位 Gemini 4 Neon high 审阅 Claude / GPT 作者产出',
        ].join('\n');
        return b;
      }
      if (pid === 'alpha') {
        return {
          project_summary: { project_id: 'alpha', name: 'Alpha · 事件去重', state: 'DRAFT', goal: '从脱敏服务记录识别仍待跟进的事件并保留来源。', baseline_confirmed: false, deliver_to: 'local' },
          oracles: [], task_counts: {}, tasks: [], verified_evidence: { tasks: [], local_verifications: [] }, evidence_gaps: [],
          pending_decisions: [{ code: 'BASELINE_CONFIRMATION_REQUIRED', message: '项目基线尚未确认：首轮终点是否为本地试用候选？' }],
          next_actions: [{ code: 'BASELINE_CONFIRMATION_REQUIRED', summary: '确认项目基线（先读取 baseline.confirm 契约）', command: "deliveryctl command.contract --payload '{\"command\":\"baseline.confirm\"}'" }],
          resource_summary: resource, cross_review_summary: { target_sha: null, status: 'not_requested' }, details: null, ...noVisual,
          markdown: '# Alpha · 事件去重\n\n状态：草案（DRAFT）· 基线未确认\n\n## 需要人的决定\n- BASELINE_CONFIRMATION_REQUIRED：确认首轮交付终点。',
        };
      }
      if (pid === 'beta') {
        return {
          project_summary: { project_id: 'beta', name: 'Beta · 日志归档', state: 'BASELINED', goal: '按天归档本地服务日志并保留校验和。', baseline_confirmed: true, baseline_ref: 'obj:sha256:9a04be7c', deliver_to: 'local' },
          oracles: [], task_counts: {}, tasks: [], verified_evidence: { tasks: [], local_verifications: [] }, evidence_gaps: [], pending_decisions: [],
          next_actions: [
            { code: 'PLAN_COMMIT_REQUIRED', summary: '提交任务计划与 Oracle 验收依据', command: "deliveryctl command.contract --payload '{\"command\":\"plan.commit\"}'" },
            { code: 'RUN_START_REQUIRED', summary: '计划提交后启动本轮运行', command: "deliveryctl command.contract --payload '{\"command\":\"run.start\"}'" },
          ],
          resource_summary: resource, cross_review_summary: { target_sha: null, status: 'not_requested' }, details: null, ...noVisual,
          markdown: '# Beta · 日志归档\n\n项目状态 **BASELINED**，尚未提交任务计划。\n\n下一步：plan.commit。',
        };
      }
      return null;
    }
    function emit(kind, scope) {
      d.cursor += 1;
      const ev = { seq: d.cursor, kind, scope_id: scope, at: new Date().toISOString() };
      setTimeout(() => {
        advanceCursor(scope, ev.seq);
        pushEvents([ev], scope);
        scheduleRefresh();
      }, 60);
    }
    const fail = (status, body) => { throw new ApiError(status, body, 'HTTP ' + status); };
    const ptr = (s) => String(s).replace(/~/g, '~0').replace(/\//g, '~1');

    function computeDiff(changes) {
      const diff = [];
      for (const [name, st] of Object.entries(changes.groups || {})) {
        const g = d.groups[name];
        if (!g) fail(400, { code: 'RESOURCE_CONFIG_INVALID', message: '未知资源组 ' + name });
        for (const [k, v] of Object.entries(st)) {
          if (!['enabled', 'maxConcurrent', 'hostReserve'].includes(k)) fail(400, { code: 'INPUT_INVALID', message: '不支持的字段 ' + k });
          if (k === 'enabled' ? typeof v !== 'boolean' : !Number.isInteger(v) || v < 0) fail(400, { code: 'RESOURCE_CONFIG_INVALID', message: name + '.' + k + ' 取值无效' });
          if (g[k] !== v) diff.push({ op: 'replace', path: '/groups/' + ptr(name) + '/' + k, before: g[k], after: v });
        }
        const max = 'maxConcurrent' in st ? st.maxConcurrent : g.maxConcurrent;
        const res = 'hostReserve' in st ? st.hostReserve : g.hostReserve;
        if (res > max) fail(400, { code: 'RESOURCE_CONFIG_INVALID', message: name + '：hostReserve 不能超过 maxConcurrent' });
      }
      for (const [id, st] of Object.entries(changes.options || {})) {
        const o = optionById(id);
        if (!o) fail(400, { code: 'RESOURCE_CONFIG_INVALID', message: '未知条目 ' + id });
        if (typeof st.enabled !== 'boolean') fail(400, { code: 'RESOURCE_CONFIG_INVALID', message: id + '.enabled 须为布尔值' });
        if (o.enabled !== st.enabled) diff.push({ op: 'replace', path: '/options/' + ptr(id) + '/enabled', before: o.enabled, after: st.enabled });
      }
      return diff;
    }
    function update(body) {
      const current = revision();
      if (body.expected_configuration_revision !== current) {
        fail(409, {
          code: 'RESOURCE_CONFIG_CONFLICT', message: '配置修订已变化，拒绝写入',
          expected_configuration_revision: body.expected_configuration_revision, actual_configuration_revision: current,
          diff: d.externalDiff || [{ op: 'replace', path: '/', before: '(你的基线)', after: '(磁盘现值)' }],
          current_groups: groupsView(),
        });
      }
      const diff = computeDiff(body.changes || {});
      if (body.dry_run) {
        const snapshot = clone({ groups: d.groups, options: d.options });
        applyChanges(body.changes || {});
        const target = revision();
        const groups = groupsView();
        d.groups = snapshot.groups;
        d.options = snapshot.options;
        return { applied: false, dry_run: true, previous_configuration_revision: current, target_configuration_revision: target, diff, groups };
      }
      if (!body.request_id) fail(400, { code: 'INPUT_INVALID', message: 'dry_run=false 时 request_id 必填' });
      applyChanges(body.changes || {});
      d.externalDiff = null;
      const next = revision();
      emit('resources.updated', 'authority');
      return { applied: true, dry_run: false, previous_configuration_revision: current, configuration_revision: next, diff,
        backup_ref: 'config-backups/' + current.slice(7, 19) + '.json', groups: groupsView() };
    }
    function applyChanges(changes) {
      for (const [name, st] of Object.entries(changes.groups || {})) Object.assign(d.groups[name], st);
      for (const [id, st] of Object.entries(changes.options || {})) optionById(id).enabled = st.enabled;
    }
    function routePreview(body) {
      const groups = Array.isArray(body.config_groups) ? body.config_groups : [];
      const view = groupsView();
      const candidates = [];
      const excluded = [];
      for (const o of d.options) {
        if (!groups.includes(o.config_group)) continue;
        const item = { option_id: o.option_id, config_group: o.config_group, role: body.role, model_family: familyOf(o.model, o.harness), entry: { model: o.model, effort: o.effort, harness: o.harness } };
        const a = availabilityOf(o);
        if (!o.roles.includes(body.role)) excluded.push({ ...item, reason: 'ROLE_MISMATCH', detail: '允许角色：' + o.roles.join(', ') });
        else if (a.availability !== 'EXPECTED_AVAILABLE') excluded.push({ ...item, ...a, reason: a.basis, reasons: [a.basis] });
        else {
          const g = d.groups[o.config_group];
          const fresh = g.observation.freshness;
          const avail = view[o.config_group].available_for_admission;
          candidates.push({ ...item, availability: 'EXPECTED_AVAILABLE',
            basis: avail > 0 ? (fresh === 'fresh' ? '可准入 ' + avail : '可准入 ' + avail + ' · 额度' + (fresh === 'stale' ? '陈旧' : '未知')) : '名额已满 · 派发将排队' });
        }
      }
      return { role: body.role, config_groups: groups, configuration_revision: revision(), candidates, excluded,
        exclusions: { count: excluded.length }, ...(candidates.length ? {} : { wait_reason: 'NO_EXPECTED_AVAILABLE' }) };
    }
    function dispatch(body) {
      if (!body.task_id) fail(400, { code: 'INPUT_INVALID', message: 'task_id 必填' });
      const preview = routePreview(body);
      const chosen = preview.candidates.find((c) => !body.option_id || c.option_id === body.option_id);
      if (!chosen) fail(409, { code: 'RESOURCE_UNAVAILABLE', message: '没有符合条件的候选' });
      const avail = groupsView()[chosen.config_group].available_for_admission;
      const id = 'att-' + Math.random().toString(16).slice(2, 8);
      const a = attempt(id, body.project_id, body.task_id, avail > 0 ? 'RESERVED' : 'QUEUED', chosen.option_id, revision(), 0);
      d.attempts.push(a);
      emit('task.dispatched', body.project_id);
      if (a.state === 'RESERVED') {
        setTimeout(() => { a.state = 'RUNNING'; emit('attempt.bound', body.project_id); }, 1600);
      }
      return { attempt_id: id, state: a.state, option_id: chosen.option_id };
    }
    // Mirror home.paths.get / home.paths.update: a demo user whose COCO_HOME sits under ~/Documents (TCC-protected).
    const DEMO_USER = '/Users/demo';
    const TCC_ROOTS = ['Documents', 'Desktop', 'Downloads'].map((n) => DEMO_USER + '/' + n);
    const home = {
      current_home: DEMO_USER + '/Documents/coco-home',
      allowed_paths: [DEMO_USER + '/Work/coco-homes'],
      policy_path: DEMO_USER + '/.config/coco-delivery/allowed-paths.json',
    };
    function homePathsView() {
      const root = TCC_ROOTS.find((r) => pathCovers(r, home.current_home)) || null;
      const allowed = Boolean(root) && home.allowed_paths.some((p) => pathCovers(p, home.current_home));
      return {
        current_home: home.current_home, tcc_restricted: Boolean(root) && !allowed, allowed_by_user_policy: allowed,
        tcc_root: root, tcc_protected_roots: TCC_ROOTS.slice(), allowed_paths: home.allowed_paths.slice(),
        recommended_paths: [DEMO_USER + '/.local/state/coco-delivery', DEMO_USER + '/.cache/coco-delivery'],
        policy_path: home.policy_path,
        recoverable_action: root && !allowed
          ? '将 COCO_HOME 迁移到 recommended_paths 之一；或在为后台 Runner 授予 macOS 访问权限后，以 home.paths.update(action="add") 将其所在目录加入 allowed_paths。'
          : null,
      };
    }
    function updateHomePaths(body) {
      const invalid = (field, message) => fail(400, { code: 'INPUT_INVALID', message, field_path: '/payload/' + field });
      if (typeof body.request_id !== 'string' || !body.request_id) invalid('request_id', 'request_id 必填');
      if (body.action !== 'add' && body.action !== 'remove') invalid('action', 'action 须为 add 或 remove（演示不支持 set）');
      const raw = typeof body.path === 'string' ? body.path : '';
      if (!raw.trim()) invalid('path', 'path 须为非空字符串');
      if (/[\u0000-\u001f\u007f]/.test(raw)) invalid('path', 'path 不能包含控制字符');
      if (!raw.startsWith('/')) invalid('path', 'path 须为绝对路径');
      if (raw.split('/').includes('..')) invalid('path', 'path 不能包含 .. 路径段');
      const path = normPath(raw);
      if (path === '/') invalid('path', '不能添加文件系统根目录 /');
      if (path === DEMO_USER) invalid('path', '不能添加用户主目录本身');
      const has = home.allowed_paths.some((p) => normPath(p) === path);
      if (body.action === 'add' && !has) home.allowed_paths.push(path);
      if (body.action === 'remove') home.allowed_paths = home.allowed_paths.filter((p) => normPath(p) !== path);
      emit('home.paths.updated · ' + body.action, 'authority');
      return homePathsView();
    }
    async function handle(method, path, body) {
      await wait(140 + Math.round(Math.random() * 160));
      const url = new URL(path, location.origin);
      if (method === 'GET' && url.pathname === '/api/snapshot') {
        const pid = url.searchParams.get('project_id');
        return clone({ overview: overview(), brief: pid ? brief(pid) : null, cursor: d.cursor });
      }
      if (method === 'POST' && url.pathname === '/api/route-preview') return clone(routePreview(body || {}));
      if (method === 'POST' && url.pathname === '/api/resources/update') return clone({ accepted: true, result: update(body || {}) });
      if (method === 'POST' && url.pathname === '/api/dispatch') return clone({ accepted: true, result: dispatch(body || {}) });
      if (method === 'GET' && url.pathname === '/api/home-paths') return clone(homePathsView());
      if (method === 'POST' && url.pathname === '/api/home-paths') return clone({ accepted: true, result: updateHomePaths(body || {}) });
      return fail(404, { code: 'NOT_FOUND', message: path });
    }
    function externalEdit() {
      const g = d.groups['codex-pro'];
      const before = g.maxConcurrent;
      g.maxConcurrent = before === 4 ? 5 : 4;
      d.externalDiff = [{ op: 'replace', path: '/groups/codex-pro/maxConcurrent', before, after: g.maxConcurrent }];
      emit('resources.reloaded · 外部编辑', 'authority');
      setEdStatus('演示：另一客户端已修改 codex-pro.maxConcurrent（' + before + ' → ' + g.maxConcurrent + '）。现有暂存将触发冲突。', 'warn');
    }
    // Seed a little history so the event rail is inspectable.
    setTimeout(() => {
      pushEvents([
        { seq: 4179, kind: 'attempt.bound', scope_id: 'coco-m3', at: iso(610) },
        { seq: 4180, kind: 'task.queued', scope_id: 'coco-m3', at: iso(120) },
        { seq: 4181, kind: 'resources.observed', scope_id: 'authority', at: iso(38) },
        { seq: 4182, kind: 'attempt.reserved', scope_id: 'coco-m3', at: iso(4) },
      ]);
      state.events.forEach((e) => { e.fresh = false; });
      renderEvents();
    }, 0);
    return { handle, externalEdit };
  })();

  // ---------------------------------------------------------------- boot
  selectTab(state.tab);
  renderMode();
  renderHomePaths();
  setLink(DEMO ? 'demo' : 'idle');
  loadSnapshot({ restart: true });
})();
