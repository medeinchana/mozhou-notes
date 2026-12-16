import test from 'node:test'
import assert from 'node:assert/strict'
import {
  fetchLibrary,
  deletable,
  deletionPlan,
  syncAction,
  imageBudget,
  incomingNotes,
  pictureSize,
  extractMobileEpisodeNumber,
  formatMobileEpisodeTitle,
  remoteEpisodeContext,
  localEpisodeContext,
  rewriteCandidatesForScope,
  sortMobilePcLibrary,
  sortMobileLocalLibrary,
} from './library.ts'
import { markdown, readVersion, storedEntry, withPictures } from './notebook.ts'
import { buildMobileMindmapTree, pairingUri, parsePairingInput } from './companion.ts'

test('扫码、分享与粘贴均能识别远程配对码，不能作为普通链接或局域网令牌转发', () => {
  const code = 'mozhou://pair?r=https://demo.example&d=test.test&k=sample&a=http://100.80.1.1:38485'
  assert.equal(pairingUri('配对 ' + code + '\n其他内容'), code)
  assert.equal(pairingUri('https://x.com/user/status/123'), '')
  assert.equal(parsePairingInput(code), null)
  const lan = 'mozhou://pair?url=http%3A%2F%2F192.168.0.2%3A38485&token=sample'
  assert.equal(pairingUri(lan), lan)
  assert.equal(parsePairingInput(lan).url, 'http://192.168.0.2:38485')
})

test('目录不含大图及转写，笔记用二进制保存图片，展示恢复链接', () => {
  const src = 'data:image/jpeg;base64,/9j/'
  const note = { body: '![图](/media/lesson.jpg)', pictures: { '/media/lesson.jpg': src },
    media: { frames: [{ src, seconds: 1 }], text: '口述内容' }, segments: [{text:'字幕'}] }
  const row = storedEntry(note)
  assert.equal(row.summary.cachedBytes, 3)
  assert.equal(row.summary.frameBytes, 3)
  assert.ok(row.summary.contentBytes > 0)
  for (const key of ['pictures','body','media','segments']) assert.equal(key in row.summary, false)
  assert.ok(row.note.pictures['/media/lesson.jpg'] instanceof Blob)
  assert.equal(row.note.media.frames[0].src.size, 3)
  assert.equal(withPictures(note), '![图](' + src + ')')
  assert.equal(note.body, '![图](/media/lesson.jpg)')
  assert.equal(withPictures({body:note.body}, true), '*配图未离线保存*')
  assert.equal(withPictures({body:note.body}), note.body)
})

test('电脑与离线版本可只读切换，导图和导出使用所选正文，切回仍为本机草稿', () => {
  const versions = [
    { id: 'brief', style: 'concise', label: '简明', markdown: '## 摘要\n![配图](/media/brief.jpg)' },
    { id: 'main', style: 'detailed', label: '详细', markdown: '电脑原文' },
  ]
  const remote = { active_version_id: 'main', versions, markdown: '电脑原文' }
  assert.equal(readVersion(remote).body, '电脑原文')
  assert.equal(readVersion(remote, 'brief').body, versions[0].markdown)
  const { note, summary } = storedEntry({ active_version_id: 'main', versions, body: '本机草稿', pending: true })
  assert.equal(summary.version_count, 2)
  assert.equal('versions' in summary, false)
  assert.equal(note.versions[1].markdown, '')
  const { preview, body } = readVersion(note, 'brief')
  assert.equal(preview.label, '简明')
  assert.equal(buildMobileMindmapTree(body, '').branches[0].title, '摘要')
  const file = markdown({ ...note, body, pictures: { '/media/brief.jpg': 'data:image/jpeg;base64,/9j/' } })
  assert.equal(new TextDecoder().decode(file), '## 摘要\n![配图](data:image/jpeg;base64,/9j/)')
  for (const id of ['', 'main', 'removed']) {
    assert.equal(readVersion(note, id).body, '本机草稿')
    assert.equal(readVersion(note, id).preview, undefined)
  }
  assert.equal(note.pending, true)
  assert.equal(versions[1].markdown, '电脑原文')
})

test('单版本也能看到风格，正文只读顶层，离线保存仍有版本名', () => {
  const remote = { active_version_id: 'original', markdown: '正文',
    versions: [{ id: 'original', label: '墨舟课程笔记', style: 'skill' }] }
  const view = readVersion(remote)
  assert.equal(view.versions[0].label, '墨舟课程笔记')
  assert.equal(view.body, '正文')
  const { note, summary } = storedEntry({ body: view.body, active_version_id: view.active, versions: view.versions })
  assert.equal(summary.version_count, 1)
  assert.equal(readVersion(note).versions[0].label, '墨舟课程笔记')
  assert.equal(note.versions[0].markdown, '')
})

test('部分版本缺正文时其余版本仍可点选，旧摘要不能冒充其他版本的正文', () => {
  const note = { active_version_id: 'a', markdown: '本篇正文', versions: [
    { id: 'a', label: '课程笔记', style: 'skill' },
    { id: 'b', label: '速览', style: 'minimal' },
    { id: 'c', label: '深度精读', style: 'detailed', markdown: '另一份内容' },
    { id: 'd', label: '旧版', style: '', markdown: '  ' },
  ] }
  const selected = readVersion(note, 'c')
  assert.deepEqual(selected.versions.map(v => v.id), ['a', 'c'])
  assert.equal(selected.body, '另一份内容')
  assert.equal(selected.incomplete, true)
  for (const id of ['b', 'd', 'removed']) {
    assert.equal(readVersion(note, id).body, '本篇正文')
    assert.equal(readVersion(note, id).preview, undefined)
  }
  assert.equal(readVersion({ markdown: '旧正文', version_count: 2 }).incomplete, true)
  assert.equal(readVersion({ markdown: '旧正文' }).body, '旧正文')
  assert.equal(readVersion({ body: '手记' }).versions.length, 0)
})

test('配图预算只限制新增图片，不删除已有内容，不接受任意异常设置', () => {
  assert.equal(pictureSize('data:image/png;base64,AA=='), 1)
  assert.equal(pictureSize('data:image/jpeg;base64,AAAAAAA='), 5)
  assert.equal(imageBudget(64, 1048576), 63 * 1048576)
  assert.equal(imageBudget(32, 64 * 1048576), 0)
  assert.equal(imageBudget(0, 0), 0)
  assert.equal(imageBudget(NaN, 0), 64 * 1048576)
})

test('只同步当前配对的关联笔记，电脑删除后不重建，未上传的手机修改优先保留', () => {
  const pc = { status:'SUCCESS', title:'旧', stamp:'1' }
  const local = { title:'旧', topic:'高数', stamp:'1', workspace:'A', remoteId:'x', revision:'rev' }
  const run = (extra = {}, remote = pc) => syncAction({...local, ...extra}, remote, '高数', 'A')
  assert.equal(run(), 'skip')
  assert.equal(run({pending:true, workspace:'B'}), 'skip')
  assert.equal(run({pending:true}, null), 'skip')
  assert.equal(run({pending:true}, {...pc, status:'PENDING'}), 'skip')
  assert.equal(run({}, {...pc, stamp:'2'}), 'pull')
  assert.equal(run({}, {...pc, version_count:2}), 'pull')
  assert.equal(run({version_count:2}, {...pc, version_count:2}), 'skip')
  assert.equal(run({pending:true}, {...pc, version_count:2}), 'push')
  assert.equal(run({pending:true}, {...pc, stamp:'2'}), 'push')
  assert.equal(run({remoteId:undefined, pending:true}), 'push')
  assert.equal(run({remoteId:undefined}), 'skip')
  assert.equal(run({revision:undefined}), 'skip')
})

const notes = [
  { id: 'a', title: '甲', group_id: 'g', status: 'FAILED' },
  { id: 'b', title: '乙', group_id: 'g', status: 'SUCCESS' },
  { id: 'c', title: '丙', group_id: 'h', status: 'PREPARED' },
  { id: 'd', title: '丁', group_id: null, status: 'SUCCESS' },
]
const groups = [{ id: 'g', name: '高数', count: 2 }, { id: 'h', name: '英语', count: 1 }]

test('新配对只记历史目录，离线期间新完成的任务与新链接自动补齐，失败重试，本机删除不反复下载', () => {
  const first = incomingNotes(notes, null)
  assert.deepEqual([...first.seen], ['b','d'])
  assert.deepEqual(first.fresh, [])
  const copy = JSON.stringify([...first.seen])
  const remote = [...notes.map(n => n.id === 'a' ? {...n,status:'SUCCESS'} : n),
    {id:'e', status:'SUCCESS'}, {id:'f', status:'PENDING'}]
  const next = incomingNotes(remote, copy)
  assert.deepEqual(next.fresh.map(n => n.id), ['a','e'])
  next.seen.add('e')
  const retry = incomingNotes(remote, JSON.stringify([...next.seen]))
  assert.deepEqual(retry.fresh.map(n => n.id), ['a'])
  assert.deepEqual(incomingNotes(remote, 'invalid').fresh, [])
})

test('加载 200 条以后的笔记，拒绝分页漂移和残缺列表', async () => {
  const items = Array.from({ length: 421 }, (_, i) => ({ id: String(i) }))
  const all = await fetchLibrary(async page => ({ items: items.slice((page - 1) * 200, page * 200), total: 421 }))
  assert.deepEqual(all, items)
  await assert.rejects(fetchLibrary(async () => ({ items: [notes[0]], total: 2 })), /变化/)
  await assert.rejects(fetchLibrary(async () => ({ items: [], total: 2 })), /变化/)
})

test('默认只删任务。跨专题选中全部成员才可连同专题删除', () => {
  const plan = deletionPlan(notes, groups, new Set(['a', 'b', 'c', 'd']))
  assert.deepEqual(plan.folders.map(g => g.name), ['高数', '英语'])
  assert.deepEqual(plan.payload(false), { task_ids: ['a','b','c','d'], delete_groups: {} })
  assert.deepEqual(plan.payload(true), { task_ids: ['d'], delete_groups: { g: ['a','b'], h: ['c'] } })
  const part = deletionPlan(notes, groups, new Set(['a']))
  assert.deepEqual(part.payload(true), { task_ids: ['a'], delete_groups: {} })
  assert.equal(deletionPlan(notes.slice(0, 1), groups, new Set(['a'])).folders.length, 0)
})

test('队列中、处理中、未知状态、消失的任务不能组成可确认的删除请求', () => {
  for (const status of ['PENDING','TRANSCRIBING','VISUAL_ANALYZING','', 'new']) {
    assert.equal(deletable({ status }), false)
    assert.throws(() => deletionPlan([{...notes[0],status}], groups, new Set(['a'])))
  }
  assert.throws(() => deletionPlan(notes, groups, new Set(['gone'])))
  assert.throws(() => deletionPlan(notes, groups, new Set()))
})

test('仅允许明确选择的空专题被删除，服务器仍须校验该组为空', () => {
  const group = [{id:'g',name:'高数',count:0}]
  const empty = deletionPlan([], group, new Set(), '高数')
  assert.deepEqual(empty.payload(true), {task_ids:[], delete_groups:{g:[]}})
  assert.throws(() => deletionPlan(notes, group, new Set(), '高数'))
  assert.throws(() => deletionPlan([], group, new Set(), '英语'))
})

test('手机端连续阅读：专题按课程集数升序并自动跳过未完成任务，未分组按时间升序', () => {
  assert.equal(
    formatMobileEpisodeTitle('零基础入门硬件PCB设计，嘉立创EDA专业版设计PCB（电赛模块） p03 3.嘉立创EDA专业版安装'),
    'P03 · 3.嘉立创EDA专业版安装',
  )
  assert.equal(formatMobileEpisodeTitle('P01 · PCB导论与线宽规范'), 'P01 · PCB导论与线宽规范')
  assert.equal(formatMobileEpisodeTitle('普通单集标题'), '普通单集标题')
  assert.equal(extractMobileEpisodeNumber({ video_id: 'BV1xx_p09', title: '随意标题' }), 9)
  assert.equal(extractMobileEpisodeNumber({ title: '【强化篇】13 差分线布线' }), 13)
  assert.equal(extractMobileEpisodeNumber({ title: 'P02 原理图基础' }), 2)

  const courseRows = [
    { id: 'ep13', video_id: 'BV1_p13', title: '【强化篇】13 差分线', group_id: 'pcb', status: 'SUCCESS', created_at: '2026-12-15T10:00:00Z' },
    { id: 'ep10', video_id: 'BV1_p10', title: '【入门篇】10 覆铜', group_id: 'pcb', status: 'SUMMARIZING', created_at: '2026-12-15T09:00:00Z' },
    { id: 'ep9', video_id: 'BV1_p9', title: '【入门篇】9 线宽规则', group_id: 'pcb', status: 'SUCCESS', created_at: '2026-12-15T11:00:00Z' },
    { id: 'ep1', video_id: 'BV1_p1', title: '【入门篇】1 导学', group_id: 'pcb', status: 'SUCCESS', created_at: '2026-12-15T12:00:00Z' },
    { id: 'ep2', video_id: 'BV1_p2', title: '【入门篇】2 器件', group_id: 'pcb', status: 'FAILED', created_at: '2026-12-15T08:00:00Z' },
    { id: 'other', video_id: 'BV2_p1', title: '其他课', group_id: 'stm32', status: 'SUCCESS', created_at: '2026-12-15T07:00:00Z' },
  ]
  const ctxMid = remoteEpisodeContext(courseRows, { id: 'ep9', group_id: 'pcb' })
  assert.deepEqual(ctxMid.items.map(n => n.id), ['ep1', 'ep9', 'ep13'])
  assert.equal(ctxMid.index, 1)
  assert.equal(ctxMid.prev?.id, 'ep1')
  assert.equal(ctxMid.next?.id, 'ep13')

  const ungrouped = [
    { id: 'u2', video_id: 'v2', title: '后看的视频', group_id: null, status: 'SUCCESS', created_at: '2026-12-15T14:00:00Z' },
    { id: 'u1', video_id: 'v1', title: '先看的视频', group_id: null, status: 'SUCCESS', created_at: '2026-12-15T08:00:00Z' },
    { id: 'u3', video_id: 'v3', title: '未完成', group_id: null, status: 'PENDING', created_at: '2026-12-15T09:00:00Z' },
  ]
  const ctxUngrouped = remoteEpisodeContext([...courseRows, ...ungrouped], { id: 'u1', group_id: null })
  assert.deepEqual(ctxUngrouped.items.map(n => n.id), ['u1', 'u2'])
  assert.equal(ctxUngrouped.prev, undefined)
  assert.equal(ctxUngrouped.next?.id, 'u2')

  const localRows = [
    { id: 'l3', title: '【进阶】12 布局', topic: 'PCB', updated: 300 },
    { id: 'l1', title: '【入门】2 封装', topic: 'PCB', updated: 500 },
    { id: 'l2', title: '随手记', topic: '', updated: 100 },
  ]
  const localCtx = localEpisodeContext(localRows, { id: 'l1', topic: 'PCB' })
  assert.deepEqual(localCtx.items.map(n => n.id), ['l1', 'l3'])
  assert.equal(localCtx.next?.id, 'l3')

  assert.deepEqual(rewriteCandidatesForScope([...courseRows, ...ungrouped], 'pcb').map(n => n.id), ['ep1', 'ep9', 'ep13'])
  assert.deepEqual(rewriteCandidatesForScope([...courseRows, ...ungrouped], 'ungrouped').map(n => n.id), ['u1', 'u2'])
})

test('手机端笔记库排序：单条置顶按最新倒序，专题合集按最近活跃文件夹分组且内部严格按 P01->P101 / 第N集 / EP升序', () => {
  assert.equal(extractMobileEpisodeNumber({ title: '4小时速通四级教程 第3集 | 翻译课' }), 3)
  assert.equal(extractMobileEpisodeNumber({ title: '高数速通EP22-可降阶方程' }), 22)
  assert.equal(extractMobileEpisodeNumber({ title: '共享单车需求预测 | kaggle机器学习实战项目No.7' }), 7)
  assert.equal(
    formatMobileEpisodeTitle('【高等数学(上)】期末80分钟速通！', 'BV1DMxj6wEEN_p7'),
    'P07 · 【高等数学(上)】期末80分钟速通！',
  )

  const pcGroups = [
    { id: 'old_math', name: '高等数学', order: 1, count: 2 },
    { id: 'new_pcb', name: '嘉立创PCB', order: 2, count: 4 },
  ]
  const pcRows = [
    { id: 'p101', video_id: 'BV1_p101', title: 'PCB课程 p101 101.布线', group_id: 'new_pcb', status: 'SUCCESS', created_at: '2026-12-16T10:00:00Z' },
    { id: 'p02', video_id: 'BV1_p2', title: 'PCB课程 p02 2.认识工具', group_id: 'new_pcb', status: 'SUCCESS', created_at: '2026-12-16T09:00:00Z' },
    { id: 'p01', video_id: 'BV1_p1', title: 'PCB课程 p01 1.课程介绍', group_id: 'new_pcb', status: 'SUCCESS', created_at: '2026-12-16T08:00:00Z' },
    { id: 'p_run', video_id: 'BV1_p102', title: 'PCB课程 p102 正在生成', group_id: 'new_pcb', status: 'SUMMARIZING', created_at: '2026-12-16T10:05:00Z' },
    { id: 'm20', video_id: 'BV2_p20', title: '高数EP20', group_id: 'old_math', status: 'SUCCESS', created_at: '2026-12-10T10:00:00Z' },
    { id: 'm01', video_id: 'BV2_p1', title: '高数EP01', group_id: 'old_math', status: 'SUCCESS', created_at: '2026-12-10T08:00:00Z' },
    { id: 's_old', video_id: 's1', title: '旧单条', group_id: null, status: 'SUCCESS', created_at: '2026-12-11T08:00:00Z' },
    { id: 's_new', video_id: 's2', title: '新单条', group_id: null, status: 'SUCCESS', created_at: '2026-12-16T11:00:00Z' },
  ]
  const orderedPc = sortMobilePcLibrary(pcRows, pcGroups)
  assert.deepEqual(
    orderedPc.map(n => n.id),
    ['s_new', 's_old', 'p_run', 'p01', 'p02', 'p101', 'm01', 'm20'],
  )

  const localRows = [
    { id: 'lp10', title: 'PCB p10 10.覆铜', topic: '嘉立创PCB', updated: 5000 },
    { id: 'lp1', title: 'PCB p01 1.导学', topic: '嘉立创PCB', updated: 4000 },
    { id: 'lp2', title: 'PCB p02 2.封装', topic: '嘉立创PCB', updated: 4500 },
    { id: 'lm4', title: '四级 第4集 | 听力', topic: '四级', updated: 2000 },
    { id: 'lm3', title: '四级 第3集 | 翻译', topic: '四级', updated: 2100 },
    { id: 'ls1', title: '旧手记', topic: '', updated: 1000 },
    { id: 'ls2', title: '新手记', topic: '', updated: 6000 },
  ]
  const orderedLocal = sortMobileLocalLibrary(localRows)
  assert.deepEqual(
    orderedLocal.map(n => n.id),
    ['ls2', 'ls1', 'lp1', 'lp2', 'lp10', 'lm3', 'lm4'],
  )
})
