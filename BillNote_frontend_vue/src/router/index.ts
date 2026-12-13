import { createRouter, createWebHashHistory } from 'vue-router'
import HomePage from '@/pages/home/HomePage.vue'

const LibraryPage = () => import('@/pages/library/LibraryPage.vue')
const TaskListPage = () => import('@/pages/task/TaskListPage.vue')
const TaskPage = () => import('@/pages/task/TaskPage.vue')
const SettingsPage = () => import('@/pages/settings/SettingsPage.vue')
const SearchPage = () => import('@/pages/search/SearchPage.vue')
const NotePage = () => import('@/pages/note/NotePage.vue')
const MediaPage = () => import('@/pages/media/MediaPage.vue')

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    {
      path: '/',
      name: 'home',
      component: HomePage,
      meta: { crumb: '工作台 / 新建笔记', title: '新建笔记' },
    },
    {
      path: '/notes/:id/:tab?',
      name: 'note',
      component: NotePage,
      meta: { crumb: '笔记库 / 线性代数第 12 讲', title: '笔记详情' },
    },
    {
      path: '/library',
      name: 'library',
      component: LibraryPage,
      meta: { crumb: '笔记库', title: '笔记库' },
    },
    {
      path: '/search',
      name: 'search',
      component: SearchPage,
      meta: { crumb: '搜索笔记', title: '搜索笔记' },
    },
    {
      path: '/media',
      name: 'media',
      component: MediaPage,
      meta: { crumb: '视频区', title: '视频区' },
    },
    {
      path: '/tasks',
      name: 'tasks',
      component: TaskListPage,
      meta: { crumb: '任务', title: '任务' },
    },
    {
      path: '/tasks/:id',
      name: 'task',
      component: TaskPage,
      meta: { crumb: '任务 / 执行详情', title: '任务详情' },
    },
    {
      path: '/settings',
      name: 'settings',
      component: SettingsPage,
      meta: { crumb: '设置', title: '设置' },
    },
    {
      path: '/:pathMatch(.*)*',
      name: 'fallback',
      redirect: '/',
    },
  ],
})

router.beforeEach((to, from) => {
  // 若从笔记页意外触发未匹配锚点 hash（如历史书签 #章节名），保留在当前笔记页而不跳转空白路由
  if (to.name === 'fallback' && from.name === 'note' && from.params.id) {
    return false
  }
  return true
})

export default router
