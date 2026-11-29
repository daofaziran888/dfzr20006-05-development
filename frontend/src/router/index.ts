import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import DispatchView from '@/views/DispatchView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/accident_dispatch', name: 'accident-dispatch', component: DispatchView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
