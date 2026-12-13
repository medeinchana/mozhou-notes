import { ref } from 'vue'
import type { NoteGroup } from '@/stores/library'

// 每幅画卷均为 2 × 2，同一专题在书架、目录和搜索中共用一幅画。
const sheets = ['seasons', 'gardens', 'voyages', 'study']
export const coverCount = sheets.length * 4
const tones = [0, -32, 38, 80, -68, 132, -117, 175]
const storageKey = 'mozhou-topic-covers'
const choices = ref<Record<string, number>>({})
try {
  const saved = JSON.parse(localStorage.getItem(storageKey) || '{}')
  if (saved && typeof saved === 'object' && !Array.isArray(saved)) {
    choices.value = Object.fromEntries(Object.entries(saved).filter(([, value]) =>
      typeof value === 'number' && Number.isInteger(value) && value >= 0 && value < coverCount,
    )) as Record<string, number>
  }
} catch {
  // 本机偏好不可用时仍可显示默认封面。
}

export function chooseTopicCover(id: string, cover?: number) {
  if (cover === undefined) delete choices.value[id]
  else choices.value[id] = cover
  try {
    localStorage.setItem(storageKey, JSON.stringify(choices.value))
  } catch {
    // 禁用持久化的浏览器仍保留本次选择。
  }
}

// order 是创建专题时分配的序号，不随最近更新时间、名称、筛选或分页改变。
function topicSlot(group: NoteGroup) {
  return choices.value[group.id] ?? Math.max(0, group.order - 1)
}

export function topicCoverIndex(group: NoteGroup) {
  return topicSlot(group) % coverCount
}

export function topicCoverStyle(group: NoteGroup, preview?: number) {
  const slot = preview ?? topicSlot(group)
  const scene = slot % coverCount
  return {
    '--topic-art': `url("/brand/${sheets[Math.floor(scene / 4)]}.webp")`,
    '--scene-x': scene % 2 ? '100%' : '0%',
    '--scene-y': scene % 4 > 1 ? '100%' : '0%',
    '--scene-hue': `${tones[Math.floor(slot / coverCount) % tones.length]}deg`,
  }
}
