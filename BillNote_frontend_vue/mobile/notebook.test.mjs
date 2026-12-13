import test from 'node:test'
import assert from 'node:assert/strict'
import { strToU8, strFromU8, zipSync } from 'fflate'
import { highlights, importDocument, markdown, mediaEntry } from './notebook.ts'
import {
  buildMobileMindmapTree,
  buildMobileObsidianPayload,
  extractRemoteMediaPaths,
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
