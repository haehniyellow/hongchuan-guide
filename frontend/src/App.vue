<script setup>
import { computed, reactive, ref, onBeforeUnmount } from 'vue'

const MATERIAL_MAX = 5000
const MATERIAL_URL_MAX = 500
const SENTENCE_MAX = 300
const FIELD_LABELS = {
  topic: '讲解主题', audience: '受众和风格', duration: '视频时长',
  material: '补充资料', material_url: '资料来源链接', text: '句子内容',
}
const FIELD_LIMITS = {
  topic: { min: 2, max: 100 }, audience: { min: 1, max: 100 }, duration: { min: 1, max: 30 },
  material: { max: MATERIAL_MAX }, material_url: { max: MATERIAL_URL_MAX }, text: { min: 1, max: SENTENCE_MAX },
}

const form = reactive({ topic: '红船精神是怎么来的', audience: '小学三年级学生，像讲故事', duration: '约 1 分钟', material: '', material_url: '' })
const drafts = reactive({})
const materialOver = computed(() => form.material.length > MATERIAL_MAX)
const materialUrlOver = computed(() => form.material_url.length > MATERIAL_URL_MAX)
const project = ref(null)
const loading = ref(false)
const error = ref('')
const video = ref(null)
const videoBusy = ref(false)
const videoErr = ref('')
let poll = null
function stopPoll() { if (poll) { clearInterval(poll); poll = null } }
onBeforeUnmount(stopPoll)

// 后端 422 的 detail 可能是字符串（新版校验处理器）或数组（FastAPI 默认格式），两种都要转成人话。
function formatDetail(detail, status) {
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    return detail.map((err) => {
      const loc = Array.isArray(err?.loc) ? err.loc : []
      const field = String(loc[loc.length - 1] ?? '')
      const label = FIELD_LABELS[field] || field || '请求内容'
      const meta = FIELD_LIMITS[field] || {}
      const ctx = err?.ctx || {}
      const cur = typeof err?.input === 'string' ? `，当前 ${err.input.length} 字` : ''
      const type = String(err?.type || '')
      if (type.includes('too_long')) return `${label}最多 ${ctx.max_length ?? meta.max} 字${cur}`
      if (type.includes('too_short')) return `${label}至少 ${ctx.min_length ?? meta.min} 字${cur}`
      if (type === 'missing') return `${label}不能为空`
      if (type.includes('string_type')) return `${label}应为文本`
      return err?.msg ? `${label}不合法：${err.msg}` : `${label}不合法`
    }).join('；')
  }
  return `请求失败（${status}）`
}

async function call(url, method, body) {
  let res
  try {
    res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) })
  } catch (e) {
    throw new Error('连不上后端：请先运行 start.bat（或 bash start.sh）等后端就绪，再刷新页面重试')
  }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(formatDetail(data.detail, res.status))
  return data
}

async function run(task) {
  error.value = ''
  try { await task() } catch (e) { error.value = e.message }
}

function validateForm() {
  const checks = [
    ['讲解主题', form.topic, 2, 100],
    ['受众和风格', form.audience, 1, 100],
    ['视频时长', form.duration, 1, 30],
    ['补充资料', form.material, 0, MATERIAL_MAX],
    ['资料来源链接', form.material_url, 0, MATERIAL_URL_MAX],
  ]
  for (const [label, value, min, max] of checks) {
    const len = (value || '').length
    if (len < min) return `${label}至少 ${min} 字，当前 ${len} 字`
    if (len > max) return `${label}最多 ${max} 字，当前 ${len} 字`
  }
  return ''
}

function generate() {
  const msg = validateForm()
  if (msg) { error.value = msg; return }
  loading.value = true
  stopPoll(); video.value = null; videoErr.value = ''; videoBusy.value = false
  run(async () => { project.value = await call('/api/scripts', 'POST', form) }).finally(() => (loading.value = false))
}

function save(s, event) {
  const text = event.target.value.trim()
  if (!text || text === s.text) return
  if (text.length > SENTENCE_MAX) {
    error.value = `句子内容最多 ${SENTENCE_MAX} 字，当前 ${text.length} 字`
    return
  }
  run(async () => {
    const d = await call(`/api/sentences/${s.id}`, 'PATCH', { text })
    s.text = d.text; s.status = d.status; s.reason = d.reason
    delete drafts[s.id]
  })
}

function remove(s) {
  run(async () => {
    await call(`/api/sentences/${s.id}`, 'DELETE')
    project.value.sentences = project.value.sentences.filter((x) => x.id !== s.id)
  })
}

function release(s) {
  run(async () => {
    const d = await call(`/api/sentences/${s.id}/release`, 'PATCH', { released: !s.released })
    s.released = d.released
  })
}

async function pollVideo() {
  if (!video.value) return
  try {
    const s = await call(`/api/videos/${video.value.id}`, 'GET')
    video.value = s
    if (s.status === '完成' || s.status === '失败') { stopPoll(); videoBusy.value = false }
  } catch (e) { stopPoll(); videoBusy.value = false; videoErr.value = e.message }
}

async function makeVideo() {
  if (!project.value) return
  videoErr.value = ''; video.value = null; videoBusy.value = true; stopPoll()
  try {
    video.value = await call('/api/videos', 'POST', { project_id: project.value.id })
    poll = setInterval(pollVideo, 1500)
  } catch (e) { videoBusy.value = false; videoErr.value = e.message }
}
</script>

<template>
  <header><b>红船数字人讲解工坊</b><small>课程作业 · 非官方网站 · AI 生成内容</small></header>
  <main>
    <section class="card">
      <h2>① 设置</h2>
      <label>讲解主题<input v-model="form.topic" list="topics" /></label>
      <datalist id="topics"><option>红船精神是怎么来的</option><option>中共一大为什么转移到南湖</option><option>基本陈列红船起航</option></datalist>
      <label>受众和风格<input v-model="form.audience" list="audiences" /></label>
      <datalist id="audiences"><option>青少年</option><option>简明</option><option>深入</option></datalist>
      <label>视频时长<input v-model="form.duration" list="durations" /></label>
      <datalist id="durations"><option>约 1 分钟</option><option>约 3 分钟</option></datalist>
      <label>补充资料（库里没有时必填）<textarea v-model="form.material" rows="5"></textarea><small :class="{ over: materialOver }">{{ form.material.length }} / {{ MATERIAL_MAX }} 字<span v-if="materialOver">，已超上限，请删减后再生成</span></small></label>
      <label>资料来源链接<input v-model="form.material_url" placeholder="https://" /><small :class="{ over: materialUrlOver }">{{ form.material_url.length }} / {{ MATERIAL_URL_MAX }} 字<span v-if="materialUrlOver">，已超上限</span></small></label>
      <button :disabled="loading" @click="generate">{{ loading ? '生成中…' : '生成讲解稿' }}</button>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </section>

    <section class="card">
      <h2>② 讲解稿</h2>
      <p v-if="!project" class="muted">填写左侧设置后生成。</p>
      <template v-else>
        <p v-if="project.mock" class="warn">当前是模拟模式（未配置 API Key），稿件直接摘自资料。</p>
        <div v-for="s in project.sentences" :key="s.id" class="row">
          <textarea :value="drafts[s.id] ?? s.text" rows="2" @input="drafts[s.id] = $event.target.value" @change="save(s, $event)"></textarea>
          <small class="count" :class="{ over: (drafts[s.id] ?? s.text).length > SENTENCE_MAX }">{{ (drafts[s.id] ?? s.text).length }} / {{ SENTENCE_MAX }} 字<span v-if="(drafts[s.id] ?? s.text).length > SENTENCE_MAX">，已超上限，保存前请删减</span></small>
          <small>{{ s.type }} · {{ s.status }} · {{ s.source_ids.join('、') || '无引用' }}<span v-if="s.released" class="badge">已人工放行</span></small>
          <span class="acts">
            <button class="link" @click="release(s)">{{ s.released ? '撤销放行' : '确认放行' }}</button>
            <button class="link" @click="remove(s)">删除</button>
          </span>
          <p v-if="s.reason" class="error reason">未通过原因：{{ s.reason }}</p>
        </div>
        <h3>资料来源</h3>
        <p v-for="src in project.sources" :key="src.id" class="muted">
          [{{ src.id }}] <a :href="src.url" target="_blank" rel="noopener">{{ src.title }}</a>
        </p>
      </template>
    </section>

    <section class="card">
      <h2>③ 成片</h2>
      <p v-if="!project" class="muted">先在左侧生成讲解稿。</p>
      <template v-else>
        <button :disabled="videoBusy" @click="makeVideo">{{ videoBusy ? '合成中…' : '生成视频' }}</button>
        <p v-if="videoErr" class="error" role="alert">{{ videoErr }}</p>
        <p v-if="video" class="muted">状态：{{ video.status }}<span v-if="video.progress"> · {{ video.progress }}</span></p>
        <p v-if="video && video.status === '失败'" class="error">{{ video.error }}</p>
        <template v-if="video && video.status === '完成'">
          <img :src="video.cover_url" class="cover" alt="封面" />
          <span class="dl">
            <a :href="video.mp4_url" download>下载 MP4</a>
            <a :href="video.cover_url" download>下载封面</a>
          </span>
        </template>
        <p class="muted">有未通过且未放行的句子时不能生成；edge-tts 配音，画面为 Wikimedia Commons 真实照片全幅背景（红船主题优先固定分类、其他主题按主题检索，搜不到时用保底湖景真实照片，完全断网且无缓存才回落程序场景）+ 代码绘制的二维讲解员按音量开合嘴，许可署名见画面左上角图注与视频目录 image_sources.json，成品标注“AI 生成”。</p>
      </template>
    </section>
  </main>
</template>

<style>
* { box-sizing: border-box; }
body { margin: 0; font-family: "PingFang SC", "Microsoft YaHei", sans-serif; background: #f5f2ed; color: #2b2320; }
header { background: #8f1818; color: #fff6e5; padding: 16px 24px; display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
main { display: grid; grid-template-columns: 300px minmax(0, 1fr) 320px; gap: 20px; padding: 20px; align-items: start; }
@media (max-width: 1000px) { main { grid-template-columns: 1fr; } }
.card { background: #fff; border-radius: 14px; padding: 18px; display: flex; flex-direction: column; gap: 12px; }
h2 { font-size: 16px; margin: 0; } h3 { font-size: 14px; margin: 8px 0 0; } p { margin: 0; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
input, textarea { width: 100%; font: inherit; padding: 8px 10px; border: 1px solid #cfc5b8; border-radius: 8px; }
button { font: inherit; background: #a8261f; color: #fff; border: 0; border-radius: 22px; padding: 10px 20px; cursor: pointer; }
button:disabled { opacity: .5; cursor: default; }
.link { background: none; color: #a8261f; padding: 0; justify-self: end; }
.row { display: grid; grid-template-columns: 1fr auto; gap: 4px; border: 1px solid #e8dfd3; border-radius: 10px; padding: 10px; }
.row textarea { grid-column: 1 / -1; resize: vertical; }
.row .count { grid-column: 1 / -1; }
.over { color: #a8261f; font-weight: 600; }
.row .reason { grid-column: 1 / -1; margin: 0; font-size: 13px; }
.row .acts { display: flex; gap: 10px; align-self: start; }
.badge { display: inline-block; margin-left: 6px; background: #e7f2e7; color: #2f7d32; border-radius: 6px; padding: 0 6px; font-size: 12px; }
.muted, small { color: #776b63; font-size: 13px; }
.error { color: #a8261f; } .warn { background: #fff8e8; padding: 8px 12px; border-radius: 8px; font-size: 13px; }
.cover { width: 100%; border-radius: 10px; border: 1px solid #e8dfd3; }
.dl { display: flex; gap: 14px; } .dl a { color: #a8261f; font-size: 14px; }
</style>
