import { useCallback, useEffect, useMemo, useState } from 'react'
import { Info } from 'lucide-react'
import { AppShell, type NavKey } from './components/AppShell'
import { LabsPage } from './pages/LabsPage'
import { OverviewPage } from './pages/OverviewPage'
import { TaskDetailPage } from './pages/TaskDetailPage'
import { TargetDraftPage } from './pages/TargetDraftPage'
import { FindingsPage } from './pages/FindingsPage'
import { AISettingsPage } from './pages/AISettingsPage'
import { AgentPage } from './pages/AgentPage'
import { LocalApplicationPage } from './pages/LocalApplicationPage'
import { SourceAuditPage } from './pages/SourceAuditPage'
import { BusinessPreparationPage } from './pages/BusinessPreparationPage'
import { OfflineReviewPage } from './pages/OfflineReviewPage'
import { createLoopbackRepository, type TaskRepository } from './lib/taskRepository'
import { safeDefaultSnapshot } from './lib/fixtures'
import { DefensePage } from './pages/DefensePage'
import type { ArtifactSummary, DashboardSnapshot, TargetDraftResult } from './lib/types'

type AppProps = { repository?: TaskRepository }

const defaultRepository = createLoopbackRepository('/api')
const navKeys: NavKey[] = ['overview', 'labs', 'agent', 'local-app', 'business-preparation', 'source-audit', 'targets', 'review', 'findings', 'settings', 'defense']

const initialNavKey = (): NavKey => {
  const requested = new URLSearchParams(window.location.search).get('page') as NavKey | null
  return requested && navKeys.includes(requested) ? requested : 'overview'
}

const pageMeta: Record<NavKey, { title: string; description: string }> = {
  overview: { title: '安全测试控制台', description: '本地优先 · 授权可控 · 人工最终确认' },
  labs: { title: '本地靶场', description: '五个固定回环入口 · 仅用于本地验证' },
  targets: { title: '目标与授权', description: '先保存草稿，再由人工确认授权范围' },
  review: { title: '离线审阅', description: '解析项目文件，不产生网络请求' },
  findings: { title: '候选与报告', description: '人工复核候选证据，不自动提交' },
  settings: { title: '系统设置', description: '模型、密钥状态、依赖和 D 盘存储' },
  agent: { title: '受控 Agent', description: '本地只读 · 有限动作 · 证据反馈 · 人工最终确认' },
  'local-app': { title: '本机应用审查', description: '精确路由 · 人工审批 · 真实只读检查 · 覆盖与报告' },
  'source-audit': { title: '源码安全审查', description: '独立目录授权 · 断网静态分析 · 文件与行号 · 人工复核' },
  'business-preparation': { title: '隔离业务验证', description: '测试会话 · 四角色对象对照 · 固定输入正负例 · 独立审批与报告' },
  defense: { title: '离线防护', description: '自有资产登记与本机日志报告' },
}

export function App({ repository = defaultRepository }: AppProps) {
  const [activeKey, setActiveKey] = useState<NavKey>(initialNavKey)
  const [snapshot, setSnapshot] = useState<DashboardSnapshot>(safeDefaultSnapshot)
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null)
  const [savedTargetResult, setSavedTargetResult] = useState<TargetDraftResult | null>(null)
  const [connectionMessage, setConnectionMessage] = useState('')
  const [artifactSummary, setArtifactSummary] = useState<ArtifactSummary>({ candidateCount: null, reportCount: null })
  const [selectedReportId, setSelectedReportId] = useState<string | null>(null)
  const [initialLoading, setInitialLoading] = useState(true)

  // The repository is an asynchronous external source; updating the snapshot is intentional.
  const refresh = useCallback(async () => {
    try {
      const next = await repository.getDashboardSnapshot()
      setSnapshot(next)
      setConnectionMessage(next.dependency?.message ?? '')
    } catch {
      setSnapshot(safeDefaultSnapshot)
      setConnectionMessage('本地执行服务暂不可用，当前任务状态未知；请恢复连接后核对')
    } finally {
      setInitialLoading(false)
    }
  }, [repository])
  const activeWork = snapshot.tasks.some(task => task.state === 'queued' || task.state === 'running' || task.state === 'paused')
  useEffect(() => {
    let active = true
    let refreshing = false
    let timer: number | undefined
    const tick = async () => {
      if (!active || refreshing || document.hidden) return
      refreshing = true
      try { await refresh() } finally { refreshing = false }
    }
    const syncVisibility = () => {
      window.clearInterval(timer)
      if (document.hidden) return
      void tick()
      timer = window.setInterval(() => { void tick() }, activeWork ? 2000 : 10000)
    }
    syncVisibility()
    document.addEventListener('visibilitychange', syncVisibility)
    return () => {
      active = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', syncVisibility)
    }
  }, [refresh, activeWork])
  useEffect(() => {
    if (activeKey !== 'overview') return
    let active = true
    let refreshing = false
    let timer: number | undefined
    const update = async () => {
      if (!active || refreshing || document.hidden) return
      refreshing = true
      try {
        const summary = await repository.getArtifactSummary()
        if (active) setArtifactSummary(summary)
      } catch {
        if (active) setArtifactSummary({ candidateCount: null, reportCount: null })
      } finally { refreshing = false }
    }
    const syncVisibility = () => {
      window.clearInterval(timer)
      if (document.hidden) return
      void update()
      timer = window.setInterval(() => { void update() }, 15000)
    }
    syncVisibility()
    document.addEventListener('visibilitychange', syncVisibility)
    return () => {
      active = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', syncVisibility)
    }
  }, [repository, activeKey])

  const selectedTask = useMemo(() => snapshot.tasks.find((task) => task.id === selectedTaskId) ?? null, [selectedTaskId, snapshot.tasks])
  const selectedLab = useMemo(() => snapshot.labs.find((lab) => lab.taskId === selectedTaskId) ?? null, [selectedTaskId, snapshot.labs])
  const selectedEvents = useMemo(() => snapshot.events.filter((event) => event.taskId === selectedTaskId), [selectedTaskId, snapshot.events])
  const navigate = (key: NavKey) => { setSelectedTaskId(null); setSelectedReportId(null); setActiveKey(key) }
  const openTask = (taskId: string) => { setSelectedTaskId(taskId); setSelectedReportId(null); setActiveKey('labs') }
  const openTaskReport = (reportId?: string) => { setSelectedTaskId(null); setSelectedReportId(reportId ?? null); setActiveKey('findings') }
  const runLabAction = useCallback(async (labId: string, action: 'start' | 'stop' | 'reset') => {
    if (action === 'start') await repository.startLab(labId)
    else if (action === 'stop') await repository.stopLab(labId)
    else await repository.resetLab(labId)
    await refresh()
  }, [refresh, repository])
  const runBatchAction = useCallback(async (action: 'start' | 'stop') => {
    if (action === 'start') await repository.startAllLabs()
    else await repository.stopAllLabs()
    await refresh()
  }, [refresh, repository])
  const runDetectionAction = useCallback(async (labId: string, action: 'start' | 'stop') => {
    if (action === 'start') await repository.startLabDetection(labId)
    else await repository.stopLabDetection(labId)
    await refresh()
  }, [refresh, repository])
  const startDockerDesktop = useCallback(async () => {
    await repository.startDockerDesktop()
    await refresh()
  }, [refresh, repository])

  let content
  if (selectedTask) {
    content = <TaskDetailPage task={selectedTask} lab={selectedLab} events={selectedEvents} repository={repository} onRefresh={refresh} onBack={() => setSelectedTaskId(null)} onOpenReport={openTaskReport} />
  } else if (activeKey === 'overview') {
    content = <OverviewPage snapshot={snapshot} artifactSummary={artifactSummary} onNavigate={navigate} onOpenTask={openTask} />
  } else if (activeKey === 'labs') {
    content = <LabsPage snapshot={snapshot} onOpenTask={openTask} onNavigate={navigate} onAction={runLabAction} onDetectionAction={runDetectionAction} onBatchAction={runBatchAction} onStartDocker={startDockerDesktop} onCheckImages={repository.getImageDependencies} />
  } else if (activeKey === 'findings') {
    content = <FindingsPage key={selectedReportId ?? 'archive'} findings={snapshot.findings} reports={snapshot.reports} repository={repository} initialSelectedReportId={selectedReportId} onArtifactSummary={setArtifactSummary} />
  } else if (activeKey === 'targets') {
    content = <TargetDraftPage savedResult={savedTargetResult} onSaved={setSavedTargetResult} repository={repository} />
  } else if (activeKey === 'settings') {
    content = <AISettingsPage repository={repository} />
  } else if (activeKey === 'agent') {
    content = <AgentPage repository={repository} snapshot={snapshot} onOpenReport={openTaskReport} />
  } else if (activeKey === 'local-app') {
    content = <LocalApplicationPage repository={repository} onOpenReport={openTaskReport} />
  } else if (activeKey === 'source-audit') {
    content = <SourceAuditPage repository={repository} onOpenReport={openTaskReport} />
  } else if (activeKey === 'business-preparation') {
    content = <BusinessPreparationPage repository={repository} />
  } else if (activeKey === 'defense') {
    content = <DefensePage repository={repository} onOpenReport={openTaskReport} />
  } else {
    content = <OfflineReviewPage repository={repository} />
  }

  const meta = pageMeta[activeKey]
  return (
    <AppShell activeKey={activeKey} onNavigate={navigate} pageTitle={meta.title} pageDescription={meta.description}>
      {initialLoading ? (
        <div className="inline-notice data-source-notice" role="status" aria-label="数据来源状态">
          <Info size={16} aria-hidden="true" />
          <span><strong>正在连接本地执行服务</strong> · 正在读取真实任务与靶场状态，请稍候。</span>
        </div>
      ) : snapshot.source === 'safe-placeholder' ? (
        <div className="inline-notice data-source-notice" role="status" aria-label="数据来源状态">
          <Info size={16} aria-hidden="true" />
          <span><strong>未连接本地执行服务</strong> · {connectionMessage || '当前任务状态未知；页面不会把失联误判为已停止。'}</span>
        </div>
      ) : null}
      {content}
    </AppShell>
  )
}

export default App
