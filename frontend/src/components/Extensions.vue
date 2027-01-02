<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { useCatalog } from '../stores/catalog'
import { useWorkflow } from '../stores/workflow'
import { useRuntime } from '../stores/runtime'

const emit = defineEmits<{ close: [] }>()
const catalog = useCatalog()
const workflow = useWorkflow()
const runtime = useRuntime()

const tab = ref<'installed' | 'install' | 'packages'>('installed')
const inv = ref<any>(null)
const error = ref<string | null>(null)
const busy = ref(false)
const expanded = ref<string | null>(null)

const form = ref({ kind: '', location: '', ref: '', subdir: '', editable: false })
const plan = ref<any>(null)
const job = ref<any>(null)
const jobLog = ref<string[]>([])

// Install missing Python dependencies of one installed extension
const fix = ref<{ id: string; name: string; packages: string[] } | null>(null)
const fixJob = ref<any>(null)
const fixLog = ref<string[]>([])
const fixError = ref<{ message: string; kind: string | null; raw: string } | null>(null)
const fixRunning = computed(() => !!fixJob.value && fixJob.value.status === 'running')

function askFix(e: any) {
  fix.value = { id: e.id, name: e.manifest?.name ?? e.id, packages: [...e.installable_python] }
  fixJob.value = null
  fixLog.value = []
  fixError.value = null
}
async function runFix() {
  if (!fix.value) return
  busy.value = true
  fixError.value = null
  fixLog.value = []
  try {
    fixJob.value = await api.installExtensionDeps(fix.value.id)
    fixLog.value = [...fixJob.value.log]
    if (fixJob.value.status !== 'running') await fixFinished()
  } catch (e: any) {
    const d = e.data?.detail
    fixError.value = { message: e.message, kind: d?.detail?.error_kind ?? null, raw: d?.detail?.output ?? '' }
    busy.value = false
  }
}
async function fixFinished() {
  if (!fixJob.value) return
  fixJob.value = await api.job(fixJob.value.job_id)
  fixLog.value = [...fixJob.value.log]
  if (fixJob.value.status === 'failed') {
    fixError.value = { message: fixJob.value.error, kind: fixJob.value.error_kind, raw: fixLog.value.join('\n') }
  }
  busy.value = false
  await Promise.all([refresh(), refreshCatalog()])
}
function closeFix() { if (!fixRunning.value) fix.value = null }
function fixOutcome(): string {
  const r = fixJob.value?.result
  if (r?.restart_required) return 'Restart needed'
  return r?.extension?.status === 'loaded' ? 'Installed and loaded' : 'Installed'
}

const pkgs = ref<any>(null)
const selected = ref<Set<string>>(new Set())

const rows = computed(() => (inv.value?.extensions ?? []).slice().sort((a: any, b: any) =>
  Number(b.active) - Number(a.active) || a.id.localeCompare(b.id)))

async function refresh() {
  try { inv.value = await api.extensions(); error.value = null } catch (e: any) { error.value = e.message }
}
async function refreshCatalog() {
  await catalog.load()
  workflow.validateNow()
}
async function act(id: string, action: string) {
  busy.value = true
  error.value = null
  try {
    try {
      await api.extensionAction(id, action)
    } catch (e: any) {
      const deps = e.data?.detail?.detail?.dependents
      if (action === 'disable' && deps?.length && confirm(`${deps.join(', ')} require ${id}. Disable them as well?`)) {
        await api.extensionAction(id, action, true)
      } else throw e
    }
    await Promise.all([refresh(), refreshCatalog()])
  } catch (e: any) { error.value = e.message } finally { busy.value = false }
}
function onAction(id: string, a: string) {
  if (a === 'retry') return retry()
  if (a === 'uninstall' && !confirm(`Uninstall ${id}? Its Python packages are kept.`)) return
  return act(id, a)
}
async function retry() {
  busy.value = true
  try { await api.retryExtensions(); await Promise.all([refresh(), refreshCatalog()]) }
  catch (e: any) { error.value = e.message } finally { busy.value = false }
}

async function makePlan() {
  busy.value = true
  error.value = null
  plan.value = null
  job.value = null
  try {
    const f = form.value
    plan.value = await api.planExtension({ kind: f.kind || undefined, location: f.location.trim(), ref: f.ref.trim(),
      subdir: f.subdir.trim(), editable: f.kind !== 'git' && f.editable })
  } catch (e: any) { error.value = e.message } finally { busy.value = false }
}
async function discard() {
  if (plan.value && !job.value) await api.discardPlan(plan.value.token).catch(() => {})
  plan.value = null
  job.value = null
  jobLog.value = []
}
async function approve() {
  if (!plan.value) return
  busy.value = true
  error.value = null
  jobLog.value = []
  try {
    job.value = await api.installExtension(plan.value.token)
    jobLog.value = [...job.value.log]
    if (job.value.status !== 'running') await finished()
  } catch (e: any) { error.value = e.message; busy.value = false }
}
async function finished() {
  if (!job.value) return
  job.value = await api.job(job.value.job_id)
  jobLog.value = [...job.value.log]
  busy.value = false
  await Promise.all([refresh(), refreshCatalog()])
}
const off = runtime.onExtensionEvent((e) => {
  if (fixJob.value && e.job_id === fixJob.value.job_id) {
    if (e.message) fixLog.value.push(e.message)
    fixJob.value = { ...fixJob.value, stage: e.stage, status: e.status }
    if (e.status !== 'running') fixFinished()
    return
  }
  if (!job.value || e.job_id !== job.value.job_id) return
  if (e.message) jobLog.value.push(e.message)
  job.value = { ...job.value, stage: e.stage, status: e.status }
  if (e.status !== 'running') finished()
})

async function loadPackages() {
  try { pkgs.value = await api.removablePackages(); selected.value = new Set() } catch (e: any) { error.value = e.message }
}
async function removeSelected() {
  const names = [...selected.value]
  if (!names.length || !confirm(`Uninstall ${names.join(', ')} from the QUANTA Python environment?`)) return
  busy.value = true
  try {
    const r = await api.removePackages(names)
    if (r.restart_required) error.value = 'Removed. Some of these packages were imported; restart the backend.'
    await Promise.all([loadPackages(), refresh()])
  } catch (e: any) { error.value = e.message } finally { busy.value = false }
}
function toggle(name: string) {
  const s = new Set(selected.value)
  s.has(name) ? s.delete(name) : s.add(name)
  selected.value = s
}
async function exportLock() {
  const data = await api.lock()
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = 'quanta-extensions.lock.json'
  a.click()
  URL.revokeObjectURL(a.href)
}

function depClass(status: string) {
  return status === 'satisfied' || status === 'found' ? 'ok'
    : status === 'not_applicable' || status === 'not_installed' ? 'muted' : status === 'incompatible' ? 'bad' : 'warnc'
}
function depSummary(e: any) {
  const d = e.dependencies
  if (!d) return []
  const all = [...d.python, ...d.extensions.filter((x: any) => !x.optional), ...d.system.filter((x: any) => !x.optional)]
  const bad = all.filter((x: any) => !['satisfied', 'found', 'not_applicable'].includes(x.status)).length
  if (!all.length) return [{ text: 'none', cls: 'muted' }]
  return [{ text: bad ? `${bad} of ${all.length} unmet` : `${all.length} met`, cls: bad ? 'warnc' : 'ok' }]
}
function sourceText(e: any) {
  const s = e.lock?.source
  if (!s) return e.location
  return `${s.location}${s.ref ? `@${s.ref}` : ''}${s.subdir ? `#${s.subdir}` : ''}${e.lock.commit ? ` (${e.lock.commit.slice(0, 10)})` : ''}`
}
function onKey(ev: KeyboardEvent) { if (ev.key === 'Escape' && !busy.value) emit('close') }

onMounted(() => { refresh(); window.addEventListener('keydown', onKey) })
onUnmounted(() => { off(); window.removeEventListener('keydown', onKey) })
</script>

<template>
  <div class="backdrop" @click.self="!busy && emit('close')">
    <div class="dialog" role="dialog" aria-label="Extensions">
      <div class="head">
        <strong>Extensions</strong>
        <nav>
          <button :class="{ on: tab === 'installed' }" @click="tab = 'installed'; refresh()">Installed</button>
          <button :class="{ on: tab === 'install' }" @click="tab = 'install'">Install</button>
          <button :class="{ on: tab === 'packages' }" @click="tab = 'packages'; loadPackages()">Packages</button>
        </nav>
        <span class="grow" />
        <button @click="exportLock">Export lock file</button>
        <button :disabled="busy" @click="emit('close')">Close</button>
      </div>
      <div v-if="inv?.restart_required" class="banner warnc">
        Restart the QUANTA backend to finish: {{ inv.restart_reasons.join('; ') }}
      </div>
      <div v-if="inv?.installer?.problem" class="banner warnc">{{ inv.installer.problem }}</div>
      <div v-if="error" class="banner bad" @click="error = null">{{ error }}</div>

      <!-- installed -->
      <div v-if="tab === 'installed'" class="body">
        <table v-if="inv">
          <thead><tr><th>Extension</th><th>Version</th><th>Location</th><th>Status</th><th>Dependencies</th><th>Compatible</th><th /></tr></thead>
          <tbody>
            <template v-for="e in rows" :key="e.path">
              <tr :class="{ dim: !e.active }" @click="expanded = expanded === e.path ? null : e.path">
                <td><div>{{ e.manifest?.name ?? e.id }}</div><div class="muted mono">{{ e.id }}</div></td>
                <td class="mono">{{ e.version ?? '?' }}</td>
                <td>{{ e.location }}</td>
                <td><span class="badge" :class="e.status === 'loaded' ? 'ok' : e.status === 'disabled' || e.status === 'shadowed' ? 'muted' : 'bad'">{{ e.status.replace('_', ' ') }}</span></td>
                <td><span v-for="b in depSummary(e)" :key="b.text" class="badge" :class="b.cls">{{ b.text }}</span></td>
                <td>
                  <span v-if="e.compatibility" class="badge" :class="e.compatibility.quanta_ok && e.compatibility.python_ok ? 'ok' : 'bad'">
                    {{ e.compatibility.quanta_ok && e.compatibility.python_ok ? 'yes' : 'no' }}
                  </span>
                </td>
                <td class="actions" @click.stop>
                  <button v-if="e.active && e.installable_python?.length && e.status !== 'disabled'" class="primary"
                    :disabled="busy" @click="askFix(e)">Install missing dependencies</button>
                  <button v-for="a in e.actions" :key="a" :disabled="busy" :class="{ danger: a === 'uninstall' }"
                    @click="onAction(e.id, a)">
                    {{ a[0].toUpperCase() + a.slice(1) }}
                  </button>
                </td>
              </tr>
              <tr v-if="expanded === e.path" class="detail">
                <td colspan="7">
                  <div v-if="e.error" class="err">{{ e.error }}</div>
                  <details v-if="e.traceback"><summary>Traceback</summary><pre class="mono">{{ e.traceback }}</pre></details>
                  <div class="grid">
                    <div class="muted">Path</div><div class="mono">{{ e.path }}</div>
                    <div class="muted">Source</div><div class="mono">{{ sourceText(e) }}</div>
                    <template v-if="e.lock"><div class="muted">Installed</div><div>{{ e.lock.installed_at }}</div></template>
                    <template v-if="e.compatibility"><div class="muted">Requires</div><div class="mono">QUANTA {{ e.compatibility.quanta ?? 'any' }}, Python {{ e.compatibility.python ?? 'any' }}</div></template>
                    <template v-if="e.dependents?.length"><div class="muted">Required by</div><div>{{ e.dependents.join(', ') }}</div></template>
                    <template v-if="e.nodes?.length"><div class="muted">Nodes</div><div>{{ e.nodes.length }} nodes, {{ e.types.length }} types</div></template>
                  </div>
                  <template v-if="e.dependencies">
                    <div v-for="d in e.dependencies.python" :key="d.requirement" class="dep">
                      <span class="badge" :class="depClass(d.status)">{{ d.status.replace('_', ' ') }}</span>
                      <span class="mono">{{ d.requirement }}</span><span v-if="d.installed" class="muted"> installed {{ d.installed }}</span>
                    </div>
                    <div v-for="d in e.dependencies.extensions" :key="d.id" class="dep">
                      <span class="badge" :class="depClass(d.status)">{{ d.status.replace('_', ' ') }}</span>
                      <span class="mono">{{ d.id }} {{ d.spec }}</span><span v-if="d.optional" class="muted"> optional</span>
                      <span v-if="d.installed_version" class="muted"> installed {{ d.installed_version }}</span>
                    </div>
                    <div v-for="d in e.dependencies.system" :key="d.name" class="dep">
                      <span class="badge" :class="depClass(d.status)">{{ d.status }}</span>
                      {{ d.name }} <span class="muted">({{ d.optional ? 'optional ' : '' }}{{ d.kind }} {{ d.check }})</span>
                      <div v-if="d.status !== 'found' && (d.instructions || d.url)" class="instr mono">{{ d.instructions }} <a v-if="d.url" :href="d.url" target="_blank" rel="noopener">{{ d.url }}</a></div>
                    </div>
                  </template>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
        <div v-else class="muted">Loading</div>
      </div>

      <!-- install -->
      <div v-if="tab === 'install'" class="body">
        <form v-if="!plan" class="form" @submit.prevent="makePlan">
          <label>Source <input v-model="form.location" class="wide" placeholder="C:\path\to\extension or https://host/repo.git" required /></label>
          <label>Type
            <select v-model="form.kind"><option value="">Detect</option><option value="local">Local directory</option><option value="git">Git repository</option></select>
          </label>
          <label v-if="form.kind !== 'local'">Git ref <input v-model="form.ref" placeholder="branch, tag or commit" /></label>
          <label>Subdirectory <input v-model="form.subdir" /></label>
          <label v-if="form.kind !== 'git'" class="check"><input v-model="form.editable" type="checkbox" /> Load in place (editable)</label>
          <div><button class="primary" type="submit" :disabled="busy || !form.location.trim()">{{ busy ? 'Reading manifests' : 'Review plan' }}</button></div>
        </form>

        <div v-else class="plan">
          <h4>Extensions</h4>
          <div v-for="x in plan.extensions" :key="x.id" class="dep">
            <span class="badge" :class="x.action === 'install' ? 'ok' : 'warnc'">{{ x.action }}</span>
            <strong>{{ x.name }}</strong> <span class="mono">{{ x.id }} {{ x.version }}</span>
            <span v-if="x.current_version" class="muted"> (installed {{ x.current_version }})</span>
            <span class="muted"> from {{ x.source_label }}{{ x.location === 'linked' ? ', in place' : '' }}</span>
            <span v-if="x.required_by.length" class="muted">, required by {{ x.required_by.join(', ') }}</span>
          </div>
          <div v-for="x in plan.enable" :key="x" class="dep"><span class="badge warnc">enable</span> <span class="mono">{{ x }}</span></div>

          <template v-if="plan.extension_dependencies.length || plan.optional.length">
            <h4>Extension dependencies</h4>
            <div v-for="(d, i) in plan.extension_dependencies" :key="'r' + i" class="dep">
              <span class="badge" :class="depClass(d.status === 'install' || d.status === 'upgrade' || d.status === 'enable' ? 'satisfied' : d.status)">{{ d.status }}</span>
              <span class="mono">{{ d.id }} {{ d.spec }}</span> <span class="muted">for {{ d.required_by }}</span>
              <span v-if="d.installed_version" class="muted">, installed {{ d.installed_version }}</span>
              <span v-if="d.available_version" class="muted">, source has {{ d.available_version }}</span>
              <span v-if="d.detail" class="muted">, {{ d.detail }}</span>
            </div>
            <div v-for="(d, i) in plan.optional" :key="'o' + i" class="dep">
              <span class="badge" :class="depClass(d.status)">optional, {{ d.status.replace('_', ' ') }}</span>
              <span class="mono">{{ d.id }} {{ d.spec }}</span> <span class="muted">for {{ d.required_by }}</span>
            </div>
          </template>

          <h4>Python packages</h4>
          <div v-if="!plan.python.satisfied.length && !plan.python.missing.length && !plan.python.incompatible.length" class="muted">None declared</div>
          <div v-for="k in ['missing', 'incompatible', 'satisfied', 'not_applicable']" :key="k">
            <div v-for="r in plan.python[k]" :key="r.requirement + r.required_by" class="dep">
              <span class="badge" :class="depClass(k === 'missing' ? 'missing' : k)">{{ k.replace('_', ' ') }}</span>
              <span class="mono">{{ r.requirement }}</span><span v-if="r.installed" class="muted"> installed {{ r.installed }}</span>
              <span class="muted"> for {{ r.required_by }}</span>
            </div>
          </div>
          <div v-if="plan.python.changes.length" class="changes">
            <div class="muted">{{ plan.installer.name }} will change:</div>
            <div v-for="c in plan.python.changes" :key="c.name" class="mono">
              {{ c.action }} {{ c.name }} {{ c.from ?? '' }}{{ c.from ? ' -> ' : '' }}{{ c.to ?? 'removed' }}
              <span v-if="c.affects?.length" class="warn"> used by {{ c.affects.join(', ') }}</span>
            </div>
          </div>

          <template v-if="plan.system.length">
            <h4>System prerequisites</h4>
            <div v-for="s in plan.system" :key="s.name + s.required_by" class="dep">
              <span class="badge" :class="s.status === 'found' ? 'ok' : s.optional ? 'muted' : 'warnc'">{{ s.status }}</span>
              {{ s.name }} <span class="muted">({{ s.optional ? 'optional ' : '' }}{{ s.kind }} {{ s.check }}) for {{ s.required_by }}</span>
              <span v-if="s.found_at" class="muted mono"> {{ s.found_at }}</span>
              <div v-if="s.status !== 'found' && (s.instructions || s.url)" class="instr mono">{{ s.instructions }} <a v-if="s.url" :href="s.url" target="_blank" rel="noopener">{{ s.url }}</a></div>
            </div>
          </template>

          <div v-for="e in plan.errors" :key="e" class="banner bad">{{ e }}</div>
          <div v-for="w in plan.warnings" :key="w" class="banner warnc">{{ w }}</div>
          <div v-if="plan.restart_required" class="banner warnc">Restart required after installing: {{ plan.restart_reasons.join('; ') }}</div>

          <div v-if="!job" class="buttons">
            <span v-if="plan.ok" class="muted">Extensions run unsandboxed with your user permissions.</span>
            <span class="grow" />
            <button :disabled="busy" @click="discard">Cancel</button>
            <button class="primary" :disabled="busy || !plan.ok" @click="approve">Approve and install</button>
          </div>

          <div v-if="job" class="job">
            <div><strong>Installation {{ job.status }}</strong> <span class="muted">({{ job.stage }})</span></div>
            <pre class="mono">{{ jobLog.join('\n') }}</pre>
            <div v-if="job.error" class="banner bad">{{ job.error }}</div>
            <div v-if="job.result?.restart_required" class="banner warnc">Restart the QUANTA backend to load the new code.</div>
            <div v-if="job.status !== 'running'" class="buttons"><span class="grow" />
              <button @click="discard">Install another</button>
              <button class="primary" @click="discard(); tab = 'installed'; refresh()">Show installed</button>
            </div>
          </div>
        </div>
      </div>

      <!-- install missing dependencies -->
      <div v-if="fix" class="backdrop inner" @click.self="closeFix">
        <div class="confirm" role="dialog" aria-label="Install missing dependencies">
          <h4>Install missing dependencies for {{ fix.name }}</h4>
          <template v-if="!fixJob && !fixError">
            <p>The extension asks for these Python packages. QUANTA will download and install them into its own
              Python environment:</p>
            <ul class="mono"><li v-for="p in fix.packages" :key="p">{{ p }}</li></ul>
            <div class="buttons"><span class="grow" />
              <button :disabled="busy" @click="closeFix">Cancel</button>
              <button class="primary" :disabled="busy" @click="runFix">Install</button>
            </div>
          </template>
          <template v-else>
            <div v-if="fixRunning">Installing... <span class="muted">({{ fixJob.stage }})</span></div>
            <div v-else-if="fixJob?.status === 'succeeded'" class="banner" :class="fixJob.result?.restart_required ? 'warnc' : 'ok'">
              {{ fixOutcome() }}.
              <template v-if="fixJob.result?.restart_required">Restart the QUANTA backend to use the updated packages: {{ fixJob.result.restart_reasons.join('; ') }}</template>
              <template v-else-if="fixJob.result?.extension?.status !== 'loaded'">The extension did not load: {{ fixJob.result?.extension?.error ?? fixJob.result?.extension?.status }}</template>
            </div>
            <div v-if="fixError" class="banner bad">{{ fixError.message }}</div>
            <details v-if="fixError?.raw || fixLog.length"><summary>Details</summary><pre class="mono">{{ fixError?.raw || fixLog.join('\n') }}</pre></details>
            <div class="buttons"><span class="grow" />
              <button v-if="fixError && fixError.kind !== 'no_uv'" :disabled="busy" @click="fixJob = null; fixError = null">Try again</button>
              <button class="primary" :disabled="fixRunning" @click="closeFix">Close</button>
            </div>
          </template>
        </div>
      </div>

      <!-- packages -->
      <div v-if="tab === 'packages'" class="body">
        <template v-if="pkgs">
          <h4>No longer needed</h4>
          <div v-if="!pkgs.removable.length" class="muted">No packages installed for extensions are unused.</div>
          <label v-for="p in pkgs.removable" :key="p.name" class="dep check">
            <input type="checkbox" :checked="selected.has(p.name)" @change="toggle(p.name)" />
            <span class="mono">{{ p.name }} {{ p.version }}</span> <span class="muted">installed for {{ p.installed_for.join(', ') }}</span>
          </label>
          <div v-if="pkgs.removable.length" class="buttons"><button class="danger" :disabled="busy || !selected.size" @click="removeSelected">Uninstall selected</button></div>
          <h4>Still required</h4>
          <div v-if="!pkgs.kept.length" class="muted">None</div>
          <div v-for="p in pkgs.kept" :key="p.name" class="dep">
            <span class="mono">{{ p.name }} {{ p.version }}</span> <span class="muted">required by {{ p.required_by.join(', ') }}</span>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; background: #0009; z-index: 50; display: flex; align-items: center; justify-content: center; }
.dialog { width: min(1100px, 94vw); height: min(780px, 90vh); background: var(--panel); border: 1px solid var(--border); border-radius: 6px; display: flex; flex-direction: column; }
.head { display: flex; align-items: center; gap: 10px; padding: 8px 12px; border-bottom: 1px solid var(--border); }
nav { display: flex; gap: 4px; }
nav button.on { border-color: var(--accent); color: var(--accent); }
.grow { flex: 1; }
.body { overflow: auto; padding: 10px 12px; flex: 1; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; color: var(--muted); font-weight: normal; border-bottom: 1px solid var(--border); padding: 4px 6px; }
td { padding: 5px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }
tbody tr:not(.detail) { cursor: pointer; }
tbody tr:not(.detail):hover { background: var(--panel-2); }
tr.dim { opacity: .55; }
tr.detail td { background: var(--bg); }
.actions { white-space: nowrap; text-align: right; }
.actions button { margin-left: 4px; }
.badge { display: inline-block; border: 1px solid currentColor; border-radius: 3px; padding: 0 5px; font-size: 11px; margin-right: 6px; }
.ok { color: var(--ok); }
.bad { color: var(--error); }
.warnc { color: var(--warn); }
.banner { margin: 6px 12px; padding: 5px 8px; border: 1px solid currentColor; border-radius: 4px; }
.body .banner { margin: 6px 0; }
.grid { display: grid; grid-template-columns: 110px 1fr; gap: 2px 10px; margin: 6px 0; }
.dep { padding: 2px 0; }
.instr { margin: 2px 0 2px 24px; color: var(--text); }
pre { white-space: pre-wrap; max-height: 260px; overflow: auto; background: var(--bg); padding: 6px; border-radius: 4px; }
.form { display: flex; flex-direction: column; gap: 8px; max-width: 640px; }
.form label { display: flex; align-items: center; gap: 8px; color: var(--muted); }
.form label > input:not([type=checkbox]), .form select { flex: 1; }
.check { display: flex; align-items: center; gap: 6px; }
h4 { margin: 12px 0 4px; font-weight: 600; }
.changes { margin: 6px 0; padding: 6px; background: var(--bg); border-radius: 4px; }
.buttons { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.job { margin-top: 10px; }
.backdrop.inner { position: absolute; z-index: 60; }
.confirm { width: min(560px, 90vw); background: var(--panel); border: 1px solid var(--border); border-radius: 6px; padding: 12px 16px; }
.confirm h4 { margin-top: 0; }
</style>
