<script setup>
// ============================================================
// 红船数字人讲解工坊（前端单文件组件）
// 页面三区：①设置（生成参数）②讲解稿（逐句核查状态/编辑/放行）③成片（视频任务与下载）。
// 状态：form=生成表单，project=已生成稿件，drafts=每句编辑草稿，video=当前视频任务；
// 错误分两路：error 给设置/讲解稿区，videoErr 只给成片区，互不覆盖。
// ============================================================
import { computed, reactive, ref, onBeforeUnmount } from 'vue'

// 长度上限与后端 main.py 的 Field 限制保持一致（资料5000/链接500/句子300）：前端先拦、后端兜底。
const MATERIAL_MAX = 5000
const MATERIAL_URL_MAX = 500
const SENTENCE_MAX = 300
// 422 翻译映射：字段→中文名、字段→字数上下限，formatDetail 据此拼提示文案。
const FIELD_LABELS = {
  topic: '讲解主题', audience: '受众和风格', duration: '视频时长',
  material: '补充资料', material_url: '资料来源链接', text: '句子内容',
}
const FIELD_LIMITS = {
  topic: { min: 2, max: 100 }, audience: { min: 1, max: 100 }, duration: { min: 1, max: 30 },
  material: { max: MATERIAL_MAX }, material_url: { max: MATERIAL_URL_MAX }, text: { min: 1, max: SENTENCE_MAX },
}

// 表单默认值即页面预置的红船主题（datalist 另有两项）；drafts 按句子 id 存编辑草稿（供字数计数）。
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
// 视频轮询定时器管理：新任务开始或组件卸载时统一清掉，防止重复轮询。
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

// 统一请求封装：网络层失败（后端没起）给出明确指引；HTTP 错误一律经 formatDetail 转中文后抛出，
// 由 run()/makeVideo 的 catch 落到设置区(error)或成片区(videoErr)显示。
async function call(url, method, body) {
  let res
  try {
    res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) })
  } catch (e) {
    throw new Error('连不上后端：请先在项目根目录运行 npm run dev 等后端就绪，再刷新页面重试')
  }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(formatDetail(data.detail, res.status))
  return data
}

// 讲解稿区通用错误出口：执行前清旧错误，失败把异常信息写进 error 显示。
async function run(task) {
  error.value = ''
  try { await task() } catch (e) { error.value = e.message }
}

// 提交前校验：与后端上限逐项对齐，返回第一条错误文案（含上限与当前字数），空串表示通过。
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

// 生成稿件：先本地校验（不过直接提示、不发请求），重置上一支视频状态，再 POST 建稿并回填 project。
function generate() {
  const msg = validateForm()
  if (msg) { error.value = msg; return }
  loading.value = true
  stopPoll(); video.value = null; videoErr.value = ''; videoBusy.value = false
  run(async () => { project.value = await call('/api/scripts', 'POST', form) }).finally(() => (loading.value = false))
}

// 保存改句：去空白后与原句相同则跳过；超过 300 字直接提示不发请求；
// 成功后同步后端返回的新状态与原因并清草稿；失败保留草稿与超限计数方便继续改。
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

// 删除句子：DELETE 成功后从本地列表过滤；失败由 run() 提示且列表不变。
function remove(s) {
  run(async () => {
    await call(`/api/sentences/${s.id}`, 'DELETE')
    project.value.sentences = project.value.sentences.filter((x) => x.id !== s.id)
  })
}

// 确认放行/撤销：只切换 released 标记（不改核查状态），页面徽章与出片闸门都看这个标记。
function release(s) {
  run(async () => {
    const d = await call(`/api/sentences/${s.id}/release`, 'PATCH', { released: !s.released })
    s.released = d.released
  })
}

// 单次轮询查询视频状态：完成/失败即停表；查询失败走成片区错误通道并停表，避免死轮询。
async function pollVideo() {
  if (!video.value) return
  try {
    const s = await call(`/api/videos/${video.value.id}`, 'GET')
    video.value = s
    if (s.status === '完成' || s.status === '失败') { stopPoll(); videoBusy.value = false }
  } catch (e) { stopPoll(); videoBusy.value = false; videoErr.value = e.message }
}

// 发起合成：未生成稿件直接返回；后端闸门拒绝时错误进 videoErr；受理成功后每 1.5 秒轮询进度。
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
    <!-- 区①设置：生成参数表单与每项字数计数，错误显示在本区底部。 -->
      <h2>① 设置</h2>
      <label>讲解主题<input v-model="form.topic" list="topics" /></label>
      <datalist id="topics"><option>红船精神是怎么来的</option><option>中共一大为什么转移到南湖</option><option>基本陈列红船起航</option></datalist>
      <label>受众和风格<input v-model="form.audience" list="audiences" /></label>
      <datalist id="audiences"><option>青少年</option><option>简明</option><option>深入</option></datalist>
      <label>视频时长<input v-model="form.duration" list="durations" /></label>
      <datalist id="durations"><option>约 1 分钟</option><option>约 3 分钟</option></datalist>
      <!-- 补充资料计数器：超限实时变红，提交前由 validateForm 拦截（与后端 5000 上限一致）。 -->
      <label>补充资料（库里没有时必填）<textarea v-model="form.material" rows="5"></textarea><small :class="{ over: materialOver }">{{ form.material.length }} / {{ MATERIAL_MAX }} 字<span v-if="materialOver">，已超上限，请删减后再生成</span></small></label>
      <label>资料来源链接<input v-model="form.material_url" placeholder="https://" /><small :class="{ over: materialUrlOver }">{{ form.material_url.length }} / {{ MATERIAL_URL_MAX }} 字<span v-if="materialUrlOver">，已超上限</span></small></label>
      <button :disabled="loading" @click="generate">{{ loading ? '生成中…' : '生成讲解稿' }}</button>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </section>

    <section class="card">
    <!-- 区②讲解稿：逐句显示类型/核查状态/引用来源，编辑框带草稿字数计数，未通过原因在句子下方。 -->
      <h2>② 讲解稿</h2>
      <p v-if="!project" class="muted">填写左侧设置后生成。</p>
      <template v-else>
        <p v-if="project.mock" class="warn">当前是模拟模式（未配置 API Key），稿件直接摘自资料。</p>
        <div v-for="s in project.sentences" :key="s.id" class="row">
          <!-- 句子编辑框：显示值取草稿优先，下方计数按草稿长度算，超 300 字保存被拦并提示。 -->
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
    <!-- 区③成片：合成按钮、进度与错误、封面预览和 MP4/封面下载链接。 -->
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
/* 布局：桌面三栏（设置/讲解稿/成片），1000px 以下单列堆叠；.over 与 .row .count 是字数超限的红色提示样式（讲解可跳过样式段）。 */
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
