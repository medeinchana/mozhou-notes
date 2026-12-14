import test from 'node:test'
import assert from 'node:assert/strict'
import { strToU8, strFromU8, zipSync } from 'fflate'
import { highlights, importDocument, markdown, mediaEntry } from './notebook.ts'
import {
  buildMobileMindmapTree,
  buildMobileObsidianPayload,
  extractRemoteMediaPaths,
  organizeTranscriptSegments,
  parsePairingInput,
  rewriteRemoteMediaMarkdown,
} from './companion.ts'

test('离线摘录保留原句顺序，并限制在五条以内', () => {
  const lines = Array.from({ length: 17 }, (_, i) => '第' + i + '段讲解画面的层次与色彩')
  const result = highlights(lines.join('\n'))
  assert.equal(result.length, 5)
  assert.deepEqual(result, lines.filter(line => result.includes(line)))
})

test('无声视频仍可保留并导出画面', () => {
  const media = { title: '山水', seconds: 60, text: '', frames: [{ seconds: 30, src: 'data:image/jpeg;base64,/9j/' }] }
  const note = mediaEntry(media, '国画')
  assert.equal(note.source, '视频')
  assert.match(strFromU8(markdown(note)), /!\[0:30\]\(data:image\/jpeg;base64,\/9j\/\)/)
})

test('桌面专题压缩包以文件名分组，忽略非文本文件', async () => {
  const zip = zipSync({ '第一课.md': strToU8('知识点'), '图片.png': new Uint8Array(1) })
  const notes = await importDocument(new File([zip], '中文课-笔记.zip'), '')
  assert.equal(notes.length, 1)
  assert.equal(notes[0].topic, '中文课')
  assert.equal(notes[0].body, '知识点')
})

test('手机 Markdown 包保留专题结构，重复导入不会覆盖原笔记', async () => {
  const zip = zipSync({ '音乐/第一课.md': strToU8('节拍'), '未分组/随笔.md': strToU8('听后感') })
  const doc = new File([zip], '墨舟笔记.zip')
  const notes = await importDocument(doc, '')
  assert.deepEqual(notes.map(n => [n.topic, n.title]), [['音乐', '第一课'], ['', '随笔']])
  assert.notEqual(notes[0].id, (await importDocument(doc, ''))[0].id)
})

test('配对码解析兼容微信转发文本与 URL 编码参数', () => {
  const raw = '墨舟笔记配对码：mozhou://pair?url=http%3A%2F%2F192.168.31.18%3A38484&token=abcdef0123456789abcdef0123456789 复制打开'
  const parsed = parsePairingInput(raw)
  assert.deepEqual(parsed, {
    url: 'http://192.168.31.18:38484',
    token: 'abcdef0123456789abcdef0123456789',
  })
})

test('远程图文配图链接支持安卓原生代理重写与离线提取', () => {
  const md = '## 第一节\n\n![板书（01:20）](/media/vision/t1/frames/kf-0001.jpg)\n'
  assert.deepEqual(extractRemoteMediaPaths(md), ['/media/vision/t1/frames/kf-0001.jpg'])
  const proxied = rewriteRemoteMediaMarkdown(md, 'http://192.168.1.5:38484', 'tok123', true)
  assert.match(proxied, /\/remote-media\/media\/vision\/t1\/frames\/kf-0001\.jpg/)
  const webUrl = rewriteRemoteMediaMarkdown(md, 'http://192.168.1.5:38484', 'tok123', false)
  assert.match(webUrl, /http:\/\/192\.168\.1\.5:38484\/media\/vision\/t1\/frames\/kf-0001\.jpg\?token=tok123/)
})

test('移动端思维导图树支持精简与完整细节双模式', () => {
  const md = '## 一、核心原理\n### 1.1 关键步骤\n- 第一步收集样本\n- 第二步交叉比对\n'
  const tree = buildMobileMindmapTree(md, '短视频拆解', 'concise')
  assert.equal(tree.branches.length, 1)
  assert.ok(tree.totalNodes >= 2)
})

test('导图中只有表格的章节可以展开，精简保留各行要点，完整保留所有列', () => {
  const md = [
    '## 核心主旨', '- 先验证需求', '## 一、赚钱飞轮的三齿轮结构与分工', '',
    '| 模块 | 核心作用 | 杠杆效应 | 误区 |', '| :--- | ---: | :---: | --- |',
    '| **1. AI（生产端）** | **降低成本** | 缩短制作周期 | 只学工具 |',
    '| **2. 自媒体（获客端）** | 建立信任 | 内容获客 | 等上线才获客 |',
    '| **3. 产品（变现端）** | 重复交付 | 产品化 | 只有流量 |',
    '', '---', '', '## 二、样本复盘', '- 下一章',
  ].join('\r\n')
  const concise = buildMobileMindmapTree(md, '', 'concise')
  const full = buildMobileMindmapTree(md, '', 'detailed')
  const rows = full.branches[1].children
  assert.deepEqual(rows.map(r => r.title), ['1. AI（生产端）', '2. 自媒体（获客端）', '3. 产品（变现端）'])
  assert.deepEqual(rows[0].children.map(c => c.title), ['核心作用：降低成本', '杠杆效应：缩短制作周期', '误区：只学工具'])
  assert.deepEqual(concise.branches[1].children.map(r => r.children[0].title), ['降低成本', '建立信任', '重复交付'])
  assert.equal(full.branches[2].children[0].title, '下一章')
  assert.deepEqual(full.branches.map(b => b.id), concise.branches.map(b => b.id))
  assert.equal(full.totalNodes, 17)
})

test('小节内表格保留列对应关系、转义竖线和长内容，不混入目录或示例代码', () => {
  const detail = '长内容'.repeat(65)
  const md = [
    '## 目录', '| 标题 | 页码 |', '| --- | --- |', '| 跳过 | 1 |', '',
    '## 五、分层', '### 5.1 四层结构', '名称 | 单价 | 说明', '--- | --- | ---',
    '`A\\|B` |  | [原文](https://example.org)<br>补充', '第二层 | 5 | ' + detail, '',
    '~~~md', '| 代码 | 示例 |', '| --- | --- |', '| 忽略 | 内容 |', '~~~',
    '### 5.2 指标', '- 复购率',
  ].join('\n')
  const { branches } = buildMobileMindmapTree(md, '', 'detailed')
  assert.equal(branches.length, 1)
  const [levels, metrics] = branches[0].children
  assert.deepEqual(levels.children.filter(row => !row.code).map(row => row.title), ['A|B', '第二层'])
  const examples = levels.children.filter(row => row.code)
  assert.equal(examples.length, 1)
  assert.equal(examples[0].title, '| 代码 | 示例 |\n| --- | --- |\n| 忽略 | 内容 |')
  assert.equal(examples[0].children.length, 0)
  assert.deepEqual(levels.children[0].children.map(c => c.title), ['说明：原文 补充'])
  assert.equal(levels.children[1].children[1].title, '说明：' + detail)
  assert.deepEqual(metrics.children.map(c => c.title), ['复购率'])
})

test('多行表格不挤占后续要点，公式中的等号也不会覆盖列表标题', () => {
  const md = [
    '## 表格和步骤', '### 测量', '| 项 | 数值 |', '| --- | --- |',
    ...Array.from({ length: 14 }, (_, i) => `| 第${i + 1}次 | ${i} |`),
    '', '#### 推导', '- 求和公式', '  \\[', '  a + b', '  =', '  c', '  \\]', '- 核对结果',
  ].join('\n')
  for (const mode of ['concise', 'detailed']) {
    const rows = buildMobileMindmapTree(md, '', mode).branches[0].children[0].children
    assert.equal(rows.length, 17)
    assert.deepEqual(rows.slice(-4).map(row => row.title), ['第14次', '推导', '求和公式', '核对结果'])
  }
})

test('纯段落章节可以展开，真正空标题不生成占位节点', () => {
  const md = '## 原理\n\n只有一段**解释**。\n\n## 空标题\n\n---\n\n## 步骤\n### 开始\n\n说明文字。\n\n- 第一项'
  const { branches } = buildMobileMindmapTree(md, '')
  assert.deepEqual(branches[0].children.map(c => c.title), ['只有一段解释。'])
  assert.equal(branches[1].children.length, 0)
  assert.deepEqual(branches[2].children[0].children.map(c => c.title), ['第一项'])
})

test('完整细节不丢第 13 条、长标题、长句和跨行公式，精简模式仍限制长度', () => {
  const long = '精确表达式'.repeat(36) + '结尾'
  const md = [
    '## ' + long, '- 第一步', '  先换元，再代入。', '- 求导', '  $$x*y*z$$',
    ...Array.from({ length: 11 }, (_, i) => `- 第${i + 3}步`), '- ' + long,
  ].join('\n')
  const full = buildMobileMindmapTree(md, '', 'detailed').branches[0]
  assert.equal(full.title, long)
  assert.equal(full.children.length, 14)
  assert.equal(full.children[0].children[0].title, '先换元，再代入。')
  assert.match(full.children[1].children[0].title, /x\*y\*z/)
  assert.equal(full.children[12].title, '第13步')
  assert.equal(full.children[13].title, long)
  const brief = buildMobileMindmapTree(md, '').branches[0]
  assert.equal(brief.children.length, 4)
  assert.ok(brief.title.length <= 54)
})

test('课程导图保留代码、乘号、幂运算、公式和代码缩进，不渲染伪标题', () => {
  const md = [
    '## 代码', '- **平方和**：`a ** 2 + b ** 2`', '- `x = a * b * c`',
    '- $a*b*c$ 与 \\(x_i * x_j * x_k\\)', '', '## 示例', '```python',
    '# 不是标题', 'if x <= 3:', '    print(x ** 2)', '```',
  ].join('\n')
  for (const mode of ['concise', 'detailed']) {
    const { branches } = buildMobileMindmapTree(md, '', mode)
    assert.equal(branches.length, 2)
    assert.equal(branches[0].children[0].title, '平方和：a ** 2 + b ** 2')
    assert.equal(branches[0].children[1].title, 'x = a * b * c')
    assert.match(branches[0].children[2].title, /a\*b\*c.*x_i \* x_j \* x_k/)
    assert.ok(branches[1].children.length)
    if (mode === 'detailed') assert.match(branches[1].children[0].title, /if x <= 3:\n    print\(x \*\* 2\)/)
  }
})

test('普通文本和只有一级标题的导入笔记可阅读，目录和图片数据不进入导图', async () => {
  const [note] = await importDocument(new File(['一段文字\n\n下一段'], '实验记录.txt'), '')
  const plain = buildMobileMindmapTree(note.body, note.title, 'detailed')
  assert.deepEqual(plain.branches[0].children.map(n => n.title), ['一段文字', '下一段'])
  const single = buildMobileMindmapTree('# 第一章\n![原图](data:image/png;base64,AAAA)\n图中说明', '')
  assert.equal(single.branches[0].title, '第一章')
  assert.equal(single.branches[0].children[0].title, '图中说明')
  const body = '---\ntags:\n- 标签\n---\n## 章节目录\n- [内容](#1)\n## 说明\n\n示例前提。\n\n- 具体步骤\n\n结论。'
  const combined = buildMobileMindmapTree(body, '', 'detailed')
  assert.deepEqual(combined.branches.map(n => n.title), ['说明'])
  assert.deepEqual(combined.branches[0].children.map(n => n.title), ['示例前提。', '具体步骤', '结论。'])
})

test('导图仅排版原文公式，保留跨行推导、代码字面量、转义和价格', () => {
  const md = [
    '## 求解 $x^2$', '- 比较 `$HOME$` 和 $a*b$，另有 \\(x_i\\)',
    '- 单价 $12 和 $18', '- \\$x\\$', '- $$', '  \\frac{a}{b}', '  = c', '  $$',
    '', '### 代入', '| 条件 | 值 |', '| --- | --- |', '| 结果 | $a+b$ |',
    '', '```python', 'print("$x$")', '```',
  ].join('\n')
  for (const mode of ['concise', 'detailed']) {
    const chapter = buildMobileMindmapTree(md, '', mode).branches[0]
    const [comparison, price, literal, equation, section] = chapter.children
    assert.deepEqual(chapter.parts, ['求解 ', '$x^2$', ''])
    assert.deepEqual(comparison.parts, ['比较 $HOME$ 和 ', '$a*b$', '，另有 ', '\\(x_i\\)', ''])
    assert.equal(price.title, '单价 $12 和 $18')
    assert.equal(price.parts, undefined)
    assert.equal(literal.title, '$x$')
    assert.equal(literal.parts, undefined)
    assert.equal(equation.title, '$$\n\\frac{a}{b}\n= c\n$$')
    assert.equal(equation.parts[1], equation.title)
    assert.equal(section.children[0].children[0].parts[1], '$a+b$')
    if (mode === 'detailed') assert.equal(section.children[1].parts, undefined)
  }
})

test('导图保留章节前的说明，过滤来源和空标题，金额不误排成公式', () => {
  const md = '# 一节课\n来源链接：https://example.org\n\n> 说明：先阅读例题。\n\n##\n## 答案\n- 两份分别是 $12与$18，求和 $12+18$。'
  for (const mode of ['concise', 'detailed']) {
    const { branches } = buildMobileMindmapTree(md, '一节课', mode)
    assert.deepEqual(branches.map(b => b.title), ['导言', '答案'])
    assert.deepEqual(branches[0].children.map(n => n.title), ['说明：先阅读例题。'])
    assert.deepEqual(branches[1].children[0].parts, ['两份分别是 $12与$18，求和 ', '$12+18$', '。'])
  }
})

test('导图不把分隔线认成元数据，也不吞掉货币符号', () => {
  const md = '---\n## 价格\n- 单价 $12 和 $18\n---\n## 结果\n- 结束'
  const { branches } = buildMobileMindmapTree(md, '', 'detailed')
  assert.deepEqual(branches.map(n => n.title), ['价格', '结果'])
  assert.equal(branches[0].children[0].title, '单价 $12 和 $18')
})

test('整理只跳过独立语气词，保留专业词、条件语句、英文间隔及时间定位', () => {
  const parts = ['嗯，', '额定电压为5伏，', '求反正弦，', '余额和金额。', 'hello', 'world', '那么这个值是多少？']
  const result = organizeTranscriptSegments(parts.map((text, i) => ({ text, start: i + 62, end: i + 63 })))
  assert.deepEqual(result, [
    { start: 63, time: '1:03', text: '额定电压为5伏，求反正弦，余额和金额。hello world' },
    { start: 68, time: '1:08', text: '那么这个值是多少？' },
  ])
})

test('识别各级目录，后续小节继续解析，行内乘法与幂运算保留', () => {
  const first = buildMobileMindmapTree('## 目录\n- [简介](#1)\n### 第一节\n- 正文', '')
  assert.deepEqual(first.branches[0].children.map(n => n.title), ['第一节'])
  const md = '# 目录\n- [跳过](#2)\n## 运算\n### 内容目录\n- [跳过](#3)\n### **Python**示例\n- 计算 a*b*c 和 x**2 + y**2\n- **Python**API 与 *原理*'
  const { branches } = buildMobileMindmapTree(md, '', 'detailed')
  assert.deepEqual(branches.map(n => n.title), ['运算'])
  assert.deepEqual(branches[0].children.map(n => n.title), ['Python示例'])
  assert.deepEqual(branches[0].children[0].children.map(n => n.title), ['计算 a*b*c 和 x**2 + y**2', 'PythonAPI 与 原理'])
})

test('笔记压缩包和单文件支持相同的字幕类型，保留目录与正文', async () => {
  const captions = '00:00:00.100 --> 00:00:01.500\n第一句。'
  const zip = zipSync({ '计算课/第一讲.srt': strToU8(captions), '计算课/第二讲.VTT': strToU8(captions), '目录.md': strToU8('简介'), '视频.mp4': new Uint8Array(64) })
  const notes = await importDocument(new File([zip], '课程.zip'), '')
  assert.deepEqual(notes.map(n => [n.topic, n.title]), [['计算课', '第一讲'], ['计算课', '第二讲'], ['课程', '目录']])
  assert.equal(notes[0].body, captions)
})

test('移动端 Obsidian 导入协议自动生成 YAML 属性并安全剥离超大内联图片', () => {
  const payload = buildMobileObsidianPayload({
    title: '四级翻译：破局策略',
    topic: '英语学习',
    platform: 'B站',
    body: '## 核心结论\n\n![板书](data:image/jpeg;base64,/9j/4AAQSkZJRg==)\n\n绝不留空。',
  })
  assert.equal(payload.strippedImages, true)
  assert.match(payload.fullMarkdown, /^---\ntitle: "四级翻译：破局策略"/m)
  assert.ok(payload.obsidianUri.startsWith('obsidian://new?name='))
  assert.ok(!payload.obsidianUri.includes('base64'))
})
