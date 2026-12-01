import { FileText, Flag, ShieldCheck } from 'lucide-react'
import { useState, useEffect, useCallback, useRef } from 'react'
import type { TaskRepository } from '../lib/taskRepository'
import type { ArtifactSummary, Finding, FindingQueueStatus, ReportFile, ReportIndex } from '../lib/types'
import { FindingDetail } from '../components/FindingDetail'
import { FindingList } from '../components/FindingList'
import { ReportViewer } from '../components/ReportViewer'

type FindingsPageProps = {
  findings: Finding[]
  reports: ReportFile[]
  repository?: TaskRepository
  initialSelectedReportId?: string | null
  onArtifactSummary?: (summary: ArtifactSummary) => void
}

const queueLabels: Record<FindingQueueStatus, string> = {
  candidate: '候选', triaged: '已初判', confirmed: '已确认',
  submission_ready: '待人工提交', submitted: '已人工提交', rejected: '已驳回',
}

function QueueEditor({ finding, repository, onSaved }: { finding: Finding; repository: TaskRepository; onSaved: () => Promise<void> }) {
  const actions = finding.queueActions ?? []
  const [status, setStatus] = useState<FindingQueueStatus | ''>('')
  const [operator, setOperator] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  async function save() {
    if (!repository.transitionFinding || !finding.fingerprint || !finding.queueStatus || !status) return
    setBusy(true)
    try {
      await repository.transitionFinding({
        fingerprint: finding.fingerprint, expectedStatus: finding.queueStatus,
        expectedRevision: finding.reviewRevision ?? 0, status,
        operator: operator.trim(), reason: reason.trim(),
      })
      await onSaved()
    } catch (error) {
      setNotice(error instanceof Error && error.message === 'finding_status_changed'
        ? '状态已被其他操作更新，请刷新后重新核对。' : '未能保存复核记录，请核对状态和填写内容。')
    } finally { setBusy(false) }
  }
  return <section className="surface-panel agent-form">
    <h4>记录人工复核</h4>
    {finding.lastReview && <p>最近变更：{finding.lastReview.operator} · {finding.lastReview.note} · {finding.lastReview.at}</p>}
    {actions.length > 0 && <form onSubmit={event => { event.preventDefault(); void save() }}>
      <label>复核后状态<select value={status} onChange={event => setStatus(event.target.value as FindingQueueStatus | '')}>
        <option value="">请选择</option>{actions.map(action => <option key={action} value={action}>{queueLabels[action]}</option>)}
      </select></label>
      <label>复核人<input value={operator} maxLength={80} onChange={event => setOperator(event.target.value)} required /></label>
      <label>复核理由<input value={reason} maxLength={300} onChange={event => setReason(event.target.value)} required /></label>
      <button className="action-button" disabled={busy || !status || !operator.trim() || !reason.trim()}>保存人工复核记录</button>
    </form>}
    {notice && <p role="alert">{notice}</p>}
  </section>
}

export function FindingsPage({ findings: initialFindings, reports: initialReports, repository, initialSelectedReportId = null, onArtifactSummary }: FindingsPageProps) {
  const [data, setData] = useState({ findings: initialFindings, reports: initialReports, nextCursor: null as number | null })
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(Boolean(repository))
  const { findings } = data
  const [page, setPage] = useState(1)
  const [index, setIndex] = useState<ReportIndex | null>(null)
  const [preview, setPreview] = useState<{ id: string; report?: ReportFile; error?: string } | null>(null)
  const [queueFilter, setQueueFilter] = useState<FindingQueueStatus | ''>('')
  const [cursors, setCursors] = useState([0])
  const beforeId = cursors[cursors.length - 1]
  const loadRevision = useRef(0)
  const load = useCallback(async () => {
    if (!repository) return
    const revision = ++loadRevision.current
    try {
      const result = await repository.getArtifacts(false, queueFilter || undefined, beforeId)
      if (revision !== loadRevision.current) return
      setData({ ...result, nextCursor: result.nextCursor ?? null })
      if (onArtifactSummary) {
        const summary = await repository.getArtifactSummary().catch(() => ({ candidateCount: null, reportCount: null }))
        if (revision !== loadRevision.current) return
        onArtifactSummary(summary)
      }
      setNotice(result.warnings?.join('；') || '已读取本地历史结果；这些结果不代表本次靶场启动的扫描成绩。')
    }
    catch { if (revision === loadRevision.current) setNotice('本地结果读取失败，请检查服务和报告目录。') }
  }, [onArtifactSummary, repository, queueFilter, beforeId])
  const refresh = async () => { setBusy(true); await load(); setBusy(false) }
  useEffect(() => {
    let current = true
    void Promise.resolve().then(() => { if (current) return load() }).finally(() => { if (current) setBusy(false) })
    return () => { current = false; loadRevision.current += 1 }
  }, [load])
  const [selectedFindingId, setSelectedFindingId] = useState<string | null>(null)
  const [selectedReportId, setSelectedReportId] = useState<string | null>(initialSelectedReportId)
  const selectedFinding = findings.find((finding) => finding.id === selectedFindingId) ?? null
  const [refreshIndex, setRefreshIndex] = useState(0)
  const lastRefresh = useRef(0)
  const [indexError, setIndexError] = useState(false)
  useEffect(() => {
    if (!repository) return
    let current = true
    const refreshRequested = refreshIndex !== lastRefresh.current
    lastRefresh.current = refreshIndex
    void (refreshRequested ? repository.getReportIndex(page, true) : repository.getReportIndex(page)).then(result => {
      if (!current) return
      const lastPage = Math.max(1, Math.ceil(result.total / result.pageSize))
      if (page > lastPage) { setPage(lastPage); return }
      setIndex(result); setIndexError(false)
    }).catch(() => { if (current) { setIndex(null); setIndexError(true) } })
    return () => { current = false }
  }, [repository, page, refreshIndex])
  useEffect(() => {
    if (!repository || !selectedReportId) return
    let current = true
    void repository.previewReport(selectedReportId)
      .then(report => { if (current) setPreview({ id: selectedReportId, report }) })
      .catch((error: unknown) => {
        if (current) setPreview({ id: selectedReportId, error: error instanceof Error ? error.message : 'report_unavailable' })
      })
    return () => { current = false }
  }, [repository, selectedReportId, refreshIndex])
  const reports = repository ? index?.items ?? [] : initialReports
  const selectedPreview = selectedReportId && preview?.id === selectedReportId ? preview : null
  const selectedReport = repository ? selectedPreview?.report ?? null : initialReports.find(report => report.id === selectedReportId) ?? null
  const reportErrors: Record<string, string> = {
    report_missing: '这份报告已移动或删除。', report_too_large: '报告超过导出大小上限，请在本机项目目录查看。',
    report_path_not_allowed: '报告路径不在允许范围内。', report_unavailable: '报告暂时无法读取。',
  }

  return (
    <>
      <div className="page-heading">
        <div><span className="eyebrow">步骤 4 · 人工复核出口</span><h3>候选漏洞与报告</h3><p>按证据、前置条件和业务影响逐条判断；系统不会自动确认或提交补天报告。</p></div>
        <div className="page-heading-aside"><ShieldCheck size={17} aria-hidden="true" /><span>提交动作：人工完成</span></div>
      </div>
      <div className="review-safety surface-panel"><ShieldCheck size={18} aria-hidden="true" /><div><strong>这是候选，不是结论</strong><p>证据只来自本地夹具或离线审阅快照，账号、Token、完整响应和个人信息已脱敏。</p></div></div>
      {repository && <label>候选状态筛选 <select value={queueFilter} onChange={event => {
        if (event.target.value === queueFilter) return
        setBusy(true); setQueueFilter(event.target.value as FindingQueueStatus | ''); setCursors([0]); setSelectedFindingId(null)
      }}>
        <option value="">全部状态</option>{Object.entries(queueLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>}
      <div className="finding-layout">
        <FindingList findings={findings} selectedId={selectedFindingId} onSelect={(finding) => setSelectedFindingId(finding.id)} />
        <FindingDetail finding={selectedFinding} />
      </div>
      {repository && (cursors.length > 1 || data.nextCursor !== null) && <nav className="report-pagination" aria-label="候选分页">
        <button className="action-button" disabled={busy || cursors.length === 1} onClick={() => {
          setBusy(true); setSelectedFindingId(null); setCursors(current => current.slice(0, -1))
        }}>上一页候选</button>
        <span>第 {cursors.length} 页</span>
        <button className="action-button" disabled={busy || data.nextCursor === null} onClick={() => {
          const next = data.nextCursor
          if (next !== null) { setBusy(true); setSelectedFindingId(null); setCursors(current => [...current, next]) }
        }}>下一页候选</button>
      </nav>}
      {selectedFinding && repository?.transitionFinding && selectedFinding.fingerprint
        && <QueueEditor key={selectedFinding.id + ':' + (selectedFinding.reviewRevision ?? 0)} finding={selectedFinding} repository={repository} onSaved={refresh} />}
      <button className="action-button" disabled={busy} onClick={() => { setRefreshIndex(value => value + 1); void refresh() }}>{busy ? '正在读取…' : '刷新本地候选与报告'}</button>
      <p role="status">{notice}</p>
      <div className="report-workspace">
        <section className="surface-panel report-list-panel" aria-labelledby="report-list-title">
          <div className="panel-header"><div><h4 id="report-list-title">安全报告</h4><p>点击整行即可在右侧查看报告正文；文件只从项目白名单路径读取。</p></div><FileText size={20} aria-hidden="true" /></div>
          <div className="report-list">
            {reports.length === 0 ? <div className="empty-state">{indexError ? '报告目录暂时无法读取' : repository && !index ? '正在读取报告目录…' : '暂无报告文件'}</div> : reports.map((report) => (
              <button
                className="report-row"
                data-selected={selectedReportId === report.id}
                key={report.id}
                type="button"
                aria-label={`查看 ${report.name}`}
                aria-pressed={selectedReportId === report.id}
                onClick={() => setSelectedReportId(report.id)}
              >
                <span className="report-row-icon"><Flag size={16} aria-hidden="true" /></span>
                <span className="report-row-copy"><strong>{report.name}</strong><small>{report.relativePath} · 已脱敏</small></span>
                <span className="report-row-action">查看正文</span>
              </button>
            ))}
          </div>
          {index && <div className="inline-actions" aria-label="报告分页">
            <button className="action-button" type="button" disabled={page <= 1} onClick={() => setPage(page - 1)}>上一页</button>
            <span>第 {page} 页 · 共 {index.total} 份</span>
            <button className="action-button" type="button" disabled={page * index.pageSize >= index.total} onClick={() => setPage(page + 1)}>下一页</button>
          </div>}
          {index?.warnings?.length ? <p role="status">{index.warnings.join('。')}</p> : null}
        </section>
        {repository && selectedReportId && !selectedReport
          ? <section className="surface-panel report-viewer" role="status">{selectedPreview?.error ? reportErrors[selectedPreview.error] ?? '报告暂时无法读取，请检查本地服务。' : '正在读取报告…'}</section>
          : <ReportViewer key={selectedReportId ?? 'no-report'} report={selectedReport} onDownload={repository ? report => repository.downloadReport(report.id) : undefined} onClose={selectedReport ? () => { setSelectedReportId(null); setPreview(null) } : undefined} />}
      </div>
    </>
  )
}
