import test from 'node:test'
import assert from 'node:assert/strict'
import {
  buildMobileNoteMessages,
  maskApiKey,
  parseSseDeltaLine,
  resolveChatCompletionsUrl,
  selectRelevantTranscriptExcerpts,
} from './ai.ts'

test('AI 接口地址规范化：自动补全 /v1/chat/completions，并拒绝公网明文 HTTP', () => {
  assert.equal(resolveChatCompletionsUrl('https://api.deepseek.com'), 'https://api.deepseek.com/v1/chat/completions')
  assert.equal(resolveChatCompletionsUrl('https://api.deepseek.com/v1/'), 'https://api.deepseek.com/v1/chat/completions')
  assert.equal(
    resolveChatCompletionsUrl('https://dashscope.aliyuncs.com/compatible-mode/v1'),
    'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions',
  )
  assert.equal(
    resolveChatCompletionsUrl('https://generativelanguage.googleapis.com/v1beta/openai'),
    'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions',
  )
  assert.equal(
    resolveChatCompletionsUrl('http://192.168.1.10:11434/v1'),
    'http://192.168.1.10:11434/v1/chat/completions',
  )
  assert.throws(() => resolveChatCompletionsUrl('http://api.deepseek.com/v1'), /HTTPS/)
  assert.equal(maskApiKey('sk-1234567890abcdef'), 'sk-••••cdef')
})

test('笔记问答上下文构建：自动剥离内联大图 Base64，按问题检索匹配的时间戳转写片段', () => {
  const md = '## 一、电源滤波\n\n![原理图 04:12](data:image/png;base64,AAAA1111BBBB)\n\n退耦电容需紧贴 VCC 引脚放置。'
  const segments = [
    { start: 10, end: 25, text: '大家好欢迎来到第一节课程介绍。' },
    { start: 252, end: 268, text: '注意晶振下方顶层和底层都要设置禁止铺铜区，避免寄生电容影响起振。' },
    { start: 400, end: 420, text: '最后运行 DRC 检查连接性错误。' },
  ]
  const excerpts = selectRelevantTranscriptExcerpts(segments, '晶振下面为什么要禁止铺铜？')
  assert.equal(excerpts.length, 1)
  assert.equal(excerpts[0].label, '转写 04:12')
  assert.match(excerpts[0].snippet, /禁止铺铜/)

  const built = buildMobileNoteMessages({
    title: 'P05 · PCB 晶振与电源布局',
    topic: '嘉立创EDA',
    markdown: md,
    segments,
    history: [{ role: 'user', content: '上一问' }, { role: 'assistant', content: '上一答' }],
    question: '晶振下面为什么要禁止铺铜？',
  })
  assert.equal(built.messages[0].role, 'system')
  assert.equal(built.messages[0].content.includes('AAAA1111BBBB'), false)
  assert.equal(built.messages[0].content.includes('[配图：原理图 04:12]'), true)
  assert.equal(built.messages[0].content.includes('转写 04:12'), true)
  assert.equal(built.messages.at(-1)?.content, '晶振下面为什么要禁止铺铜？')
})

test('SSE 增量解析同时兼容普通 content、思考模型 reasoning_content 与 [DONE]', () => {
  assert.equal(parseSseDeltaLine(''), null)
  assert.equal(parseSseDeltaLine(': keep-alive'), null)
  assert.deepEqual(parseSseDeltaLine('data: [DONE]'), { done: true })
  assert.deepEqual(
    parseSseDeltaLine('data: {"choices":[{"delta":{"reasoning_content":"先看线宽"}}]}'),
    { content: '', reasoning: '先看线宽' },
  )
  assert.deepEqual(
    parseSseDeltaLine('data: {"choices":[{"delta":{"content":"电源线建议 30 mil"}}]}'),
    { content: '电源线建议 30 mil', reasoning: '' },
  )
})
