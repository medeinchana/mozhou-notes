import type { ApiBuiltinNoteStyle, ApiCustomNoteStyle, ApiNoteStyleOption } from '@/services/api'
import academicRules from '../../../backend/skills/note_styles/academic.md?raw'
import businessRules from '../../../backend/skills/note_styles/business.md?raw'
import detailedRules from '../../../backend/skills/note_styles/detailed.md?raw'
import examSprintRules from '../../../backend/skills/note_styles/exam_sprint.md?raw'
import feynmanRules from '../../../backend/skills/note_styles/feynman.md?raw'
import lifeJournalRules from '../../../backend/skills/note_styles/life_journal.md?raw'
import meetingMinutesRules from '../../../backend/skills/note_styles/meeting_minutes.md?raw'
import minimalRules from '../../../backend/skills/note_styles/minimal.md?raw'
import sharedRules from '../../../backend/skills/note_styles/shared.md?raw'
import taskOrientedRules from '../../../backend/skills/note_styles/task_oriented.md?raw'
import tutorialRules from '../../../backend/skills/note_styles/tutorial.md?raw'
import viralBreakdownRules from '../../../backend/skills/note_styles/viral_breakdown.md?raw'
import xiaohongshuRules from '../../../backend/skills/note_styles/xiaohongshu.md?raw'

export const DEFAULT_NOTE_FORMATS = ['toc', 'summary'] as const

function stylePrompt(rules: string): string {
  return [rules.trim(), sharedRules.trim()].join('\n\n').replace(/\r\n?/g, '\n')
}

export const FALLBACK_BUILTIN_NOTE_STYLES: ApiBuiltinNoteStyle[] = [
  {
    value: 'detailed',
    label: '深度精读（推荐）',
    category: '学习',
    description: '按问题串起概念、推导和案例。适合课后复习，弄懂每一步为什么成立。',
    prompt: stylePrompt(detailedRules),
    builtin: true,
  },
  {
    value: 'minimal',
    label: '极简速览卡片',
    category: '效率',
    description: '30 秒看懂结论、关键依据和适用条件，适合预习或课间回看。',
    prompt: stylePrompt(minimalRules),
    builtin: true,
  },
  {
    value: 'skill',
    label: '墨舟课程笔记',
    category: '学习',
    description: '从本节问题讲到能独立重做，结合板书、公式与代码，最后用一道练习检验理解。',
    prompt: '墨舟课程笔记面向各专业大学生。从具体问题讲清推导依据或操作方法，把画面独有的公式、代码、参数和结果放回对应步骤。分清讲解、画面和补充推导，疑点标真实回看位置。结尾给出能用本节内容完成的练习与简答。',
    builtin: true,
  },
  {
    value: 'tutorial',
    label: '实操教程手册',
    category: '效率',
    description: '照着屏幕一步步操作，核对代码、参数、运行结果和报错。适合编程、PCB 与实验课。',
    prompt: stylePrompt(tutorialRules),
    builtin: true,
  },
  {
    value: 'academic',
    label: '学术精读 · 论文拆解',
    category: '学习',
    description: '从研究问题追到证据，核对假设、图表和实验口径，说明结论能推广到哪里。',
    prompt: stylePrompt(academicRules),
    builtin: true,
  },
  {
    value: 'feynman',
    label: '费曼通俗讲解',
    category: '学习',
    description: '用熟悉的例子讲清难点，再换一个条件，请你预测结果、核对理由。',
    prompt: stylePrompt(feynmanRules),
    builtin: true,
  },
  {
    value: 'exam_sprint',
    label: '考试冲刺 · 考点速记',
    category: '学习',
    description: '从题干找线索，选方法、查条件、练易错点。区分老师划的重点和自拟练习。',
    prompt: stylePrompt(examSprintRules),
    builtin: true,
  },
  {
    value: 'viral_breakdown',
    label: '爆款拆解 · 运营复盘',
    category: '创作',
    description: '沿画面和台词找出转折，分析观众为什么可能继续看，再写一个可测试的新开头。',
    prompt: stylePrompt(viralBreakdownRules),
    builtin: true,
  },
  {
    value: 'xiaohongshu',
    label: '小红书干货笔记',
    category: '创作',
    description: '把一个具体问题写成适合手机阅读的分享，附短标题、实用细节和相关话题。',
    prompt: stylePrompt(xiaohongshuRules),
    builtin: true,
  },
  {
    value: 'task_oriented',
    label: '行动清单 · 执行落地',
    category: '效率',
    description: '把要交的成果拆成有先后顺序的待办，每项都能检查是否完成。',
    prompt: stylePrompt(taskOrientedRules),
    builtin: true,
  },
  {
    value: 'business',
    label: '商业分析 · 洞察简报',
    category: '效率',
    description: '围绕一项经营决策，核对用户需求、收入成本与数据口径，列出风险和验证办法。',
    prompt: stylePrompt(businessRules),
    builtin: true,
  },
  {
    value: 'meeting_minutes',
    label: '会议 / 访谈纪要',
    category: '效率',
    description: '会议分清决定、提议和待办。访谈按问题保留受访者的观点、依据和分歧。',
    prompt: stylePrompt(meetingMinutesRules),
    builtin: true,
  },
  {
    value: 'life_journal',
    label: '随笔感悟 · 读书摘录',
    category: '创作',
    description: '从一处原话或画面写起，保留上下文，展开一段短札记和一个值得回想的问题。',
    prompt: stylePrompt(lifeJournalRules),
    builtin: true,
  },
]

export const CUSTOM_STYLE_PROMPT_TEMPLATE = `面向第一次接触这个主题的读者，写一份能独立复习的中文 Markdown 笔记。根据材料选用以下部分，直接用实际问题做标题，不凑空栏目。

## 这次要解决什么
用一两句话回答核心问题，写清结论成立的前提。原片没有给出答案时，指出尚缺的依据。

## 关键过程
- 按理解或操作的先后顺序组织，每一步交代做法、原因和可观察的结果。
- 推导写明符号、单位与关键变形，公式用 LaTeX。操作保留文件名、代码缩进、参数前后值与版本对应的输出。
- 有画面材料时，把未口述的代码、板书或图表放回相应步骤。看不清的地方注明待核对和可用时间点。不能从静态画面推断操作成功。

## 容易混淆的地方
用原片中的一组对照说明哪个条件会改变结论。区分已知事实、讲者观点和自行推导。

## 合上笔记试一试
材料足够时给一道自拟练习，另起一段附答案与判断理由。`

export function formatStyleTooltip(
  styleValue: string,
  builtinStyles: ApiNoteStyleOption[],
  customStyles: ApiCustomNoteStyle[],
): string {
  const matched =
    customStyles.find(item => (item.value || item.id) === styleValue) ??
    builtinStyles.find(item => item.value === styleValue)
  if (!matched) return '选择笔记生成风格'
  const label = 'name' in matched ? matched.label || matched.name : matched.label
  return matched.description ? `${label}：${matched.description}` : label
}
