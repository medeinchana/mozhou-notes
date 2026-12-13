import type { ApiBuiltinNoteStyle, ApiCustomNoteStyle, ApiNoteStyleOption } from '@/services/api'

export const DEFAULT_NOTE_FORMATS = ['toc', 'summary'] as const

export const FALLBACK_BUILTIN_NOTE_STYLES: ApiBuiltinNoteStyle[] = [
  {
    value: 'detailed',
    label: '深度精读（推荐）',
    category: '学习',
    description: '按问题串起概念、推导和案例。适合课后复习，弄懂每一步为什么成立。',
    prompt: '用一句话回答核心问题，按前置知识、推理和案例组织正文。解释关键一步的依据，保留画面中的公式条件、代码改动和单位。对照易混情形，最后给一道可自查的题和简答。看不清的细节注明待核对。',
    builtin: true,
  },
  {
    value: 'minimal',
    label: '极简速览卡片',
    category: '效率',
    description: '30 秒看懂结论、关键依据和适用条件，适合预习或课间回看。',
    prompt: '正文约 150 字。用一句话写结论和适用条件，再给最多 4 条依据。保留会改变答案的符号、单位和例外。有必要对照时用一张小表替代列表，不重复总结。',
    builtin: true,
  },
  {
    value: 'skill',
    label: '课程笔记（Skill）',
    category: '学习',
    description: '面向大学课程，按内容讲解概念、推导、案例与实验。开启图文笔记可补记只在画面中出现的代码、板书和操作参数。',
    prompt: '按各段任务讲清概念、推导或实操验证。结合转写与可用画面，保留未口述的代码、公式和参数，缺失处标出回看位置。',
    builtin: true,
  },
  {
    value: 'tutorial',
    label: '实操教程手册',
    category: '效率',
    description: '照着屏幕一步步操作，核对代码、参数、运行结果和报错。适合编程、PCB 与实验课。',
    prompt: '从目标和已知环境开始，按操作顺序写出位置、动作和可见结果。保留代码缩进、文件名、参数前后值及单位。区分编辑、应用和验证，旧输出不能证明新代码已运行。缺少步骤就标明待核对，最后给出可观察的验收方法。',
    builtin: true,
  },
  {
    value: 'academic',
    label: '学术精读 · 论文拆解',
    category: '学习',
    description: '从研究问题追到证据，核对假设、图表和实验口径，说明结论能推广到哪里。',
    prompt: '先说明研究问题与贡献，分清作者主张、讲者解读和你的推论。理论内容列假设与推导依据，实证内容核对图表、对照条件、指标和单位。指出证据边界与未决问题，不编造文献或数值。',
    builtin: true,
  },
  {
    value: 'feynman',
    label: '费曼通俗讲解',
    category: '学习',
    description: '用熟悉的例子讲清难点，再换一个条件，请你预测结果、核对理由。',
    prompt: '选一个难点，从现象和问题出发，用日常语言解释原因，再对应到准确的术语、公式或画面。类比要讲清哪里不适用。换一个条件让读者预测，先给出自测题，再单列答案和理由。',
    builtin: true,
  },
  {
    value: 'exam_sprint',
    label: '考试冲刺 · 考点速记',
    category: '学习',
    description: '从题干找线索，选方法、查条件、练易错点。区分老师划的重点和自拟练习。',
    prompt: '区分老师明示的考试范围和建议复习内容，别推测考频或分值。按题干线索、适用条件、解题步骤、失误点整理，核对公式和画面细节。自拟练习先出题，后给答案与关键依据。',
    builtin: true,
  },
  {
    value: 'viral_breakdown',
    label: '爆款拆解 · 运营复盘',
    category: '创作',
    description: '沿画面和台词找出转折，分析观众为什么可能继续看，再写一个可测试的新开头。',
    prompt: '用真实画面和台词定位开场、转折与兑现。分开写看得到的表达和对观众反应的推测，缺数据不声称高留存或转化。提炼可迁移的结构，另写一个原创开头和可检验的改法。',
    builtin: true,
  },
  {
    value: 'xiaohongshu',
    label: '小红书干货笔记',
    category: '创作',
    description: '把一个具体问题写成适合手机阅读的分享，附短标题、实用细节和相关话题。',
    prompt: '先给 3 个切入点各异、20 字内的标题，再写可直接发布的短段正文。用具体场景引出问题，提供可照做的办法、依据和限制。保留关键参数，不虚构亲测经历或效果，结尾只留相关话题。',
    builtin: true,
  },
  {
    value: 'task_oriented',
    label: '行动清单 · 执行落地',
    category: '效率',
    description: '把要交的成果拆成有先后顺序的待办，每项都能检查是否完成。',
    prompt: '先写交付物和完成条件，再按依赖顺序用 - [ ] 列出动作、所需输入和验收办法。区分必做、可选与受阻项，只记录明确的负责人和期限，不把演示进度算作读者已完成。',
    builtin: true,
  },
  {
    value: 'business',
    label: '商业分析 · 洞察简报',
    category: '效率',
    description: '围绕一项经营决策，核对用户需求、收入成本与数据口径，列出风险和验证办法。',
    prompt: '围绕一个商业决策先给有条件的判断，解释用户、付费方、收入与成本。区分事实、估算和假设，注明数据的时间、单位与分母。证据不足时说明缺口，给出低成本验证办法，不编造市场数据。',
    builtin: true,
  },
  {
    value: 'meeting_minutes',
    label: '会议 / 访谈纪要',
    category: '效率',
    description: '会议分清决定、提议和待办。访谈按问题保留受访者的观点、依据和分歧。',
    prompt: '按议题区分已定、提议、否决和待确认，保留发言归属与后续更正。仅把明确承诺列为待办，负责人和期限缺失时写待确认。访谈按问题梳理观点与证据，不虚构共识。',
    builtin: true,
  },
  {
    value: 'life_journal',
    label: '随笔感悟 · 读书摘录',
    category: '创作',
    description: '从一处原话或画面写起，保留上下文，展开一段短札记和一个值得回想的问题。',
    prompt: '从一个真实细节写起，交代语境。仅把可逐字核对的内容写作引文，其余注明转述。区分原作者、讲者与阅读联想，不虚构亲历。用自然短段写出理解的变化，以具体问题或小行动收尾。',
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
