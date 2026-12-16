import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'
import HomePage from '@/pages/home/HomePage.vue'

const desktopRoutes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'home',
    component: HomePage,
    meta: { crumb: '工作台 / 新建笔记', title: '新建笔记' },
  },
  {
    path: '/notes/:id/:tab?',
    name: 'note',
    component: () => import('@/pages/note/NotePage.vue'),
    meta: { crumb: '笔记库 / 笔记详情', title: '笔记详情' },
  },
  {
    path: '/library',
    name: 'library',
    component: () => import('@/pages/library/LibraryPage.vue'),
    meta: { crumb: '笔记库', title: '笔记库' },
  },
  {
    path: '/search',
    name: 'search',
    component: () => import('@/pages/search/SearchPage.vue'),
    meta: { crumb: '搜索笔记', title: '搜索笔记' },
  },
  {
    path: '/media',
    name: 'media',
    component: () => import('@/pages/media/MediaPage.vue'),
    meta: { crumb: '视频区', title: '视频区' },
  },
  {
    path: '/tasks',
    name: 'tasks',
    component: () => import('@/pages/task/TaskListPage.vue'),
    meta: { crumb: '任务', title: '任务' },
  },
  {
    path: '/tasks/:id',
    name: 'task',
    component: () => import('@/pages/task/TaskPage.vue'),
    meta: { crumb: '任务 / 执行详情', title: '任务详情' },
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('@/pages/settings/SettingsPage.vue'),
    meta: { crumb: '设置', title: '设置' },
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'fallback',
    redirect: '/',
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes: desktopRoutes,
})

router.beforeEach((to, from) => {
  // 拦截笔记正文内未转写的裸 #章节名 hash，防止跳出当前阅读页
  if (to.name === 'fallback' && from.name === 'note' && from.params.id) {
    return false
  }
  return true
})

router.afterEach(to => {
  const pageTitle = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = pageTitle ? `${pageTitle} · 墨舟笔记` : '墨舟笔记'
})

export default router
