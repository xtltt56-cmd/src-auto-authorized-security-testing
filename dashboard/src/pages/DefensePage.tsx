import { useState } from 'react'
import type { TaskRepository } from '../lib/taskRepository'

const messages: Record<string, string> = {
  defense_asset_exists: '资产 ID 已登记，可以直接用它生成报告。',
  defense_file_missing: '请先登记资产，并确认 JSONL 文件位于项目 logs 目录。',
  defense_file_invalid: '日志必须是最多 8 MiB 的 UTF-8 JSONL 文件。',
  defense_log_no_records: '日志里没有可识别的记录。',
  defense_log_name_invalid: '请填写 logs 目录下的 .jsonl 文件名。',
}

export function DefensePage({ repository, onOpenReport }: { repository: TaskRepository; onOpenReport: (id: string) => void }) {
  const [id, setId] = useState('')
  const [domain, setDomain] = useState('')
  const [authorization, setAuthorization] = useState('')
  const [owned, setOwned] = useState(false)
  const [log, setLog] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [result, setResult] = useState<{ reportId: string; eventCount: number; truncated: boolean } | null>(null)
  const fail = (error: unknown) => setNotice(messages[error instanceof Error ? error.message : ''] ?? '操作未完成，请检查本地服务和输入。')

  async function register() {
    if (!repository.registerDefenseAsset) return
    setNotice(''); setBusy(true)
    try {
      const item = await repository.registerDefenseAsset({ asset_id: id.trim(), domain: domain.trim(), authorization_source: authorization.trim(), confirmed_owned: owned })
      setId(item.assetId)
      setNotice(item.confirmedOwned ? '资产已登记。' : '已保存资产登记，所有权状态待确认。')
    } catch (error) { fail(error) }
    finally { setBusy(false) }
  }

  async function createReport() {
    if (!repository.createDefenseReport) return
    setNotice(''); setBusy(true); setResult(null)
    try { setResult(await repository.createDefenseReport({ assetId: id.trim(), logName: log.trim() })) }
    catch (error) { fail(error) }
    finally { setBusy(false) }
  }

  return <>
    <div className="page-heading"><div><h3>离线防护分析</h3><p>登记自有资产，读取本机日志并生成汇总报告。</p></div></div>
    <section className="surface-panel agent-form">
      <h4>登记资产</h4>
      <form onSubmit={event => { event.preventDefault(); void register() }}>
        <label>资产 ID<input value={id} onChange={event => setId(event.target.value)} maxLength={64} required placeholder="example-site" /></label>
        <label>自有域名<input value={domain} onChange={event => setDomain(event.target.value)} maxLength={253} required /></label>
        <label>授权说明<input value={authorization} onChange={event => setAuthorization(event.target.value)} maxLength={300} /></label>
        <label><input type="checkbox" checked={owned} onChange={event => setOwned(event.target.checked)} /> 我已核对资产所有权</label>
        <button className="action-button" disabled={busy || !repository.registerDefenseAsset}>保存资产登记</button>
      </form>
    </section>
    <section className="surface-panel agent-form">
      <h4>生成日志报告</h4>
      <p>使用上方资产 ID。将 JSONL 放到项目的 logs 目录后填写文件名，报告只保存聚合计数和建议。</p>
      <form onSubmit={event => { event.preventDefault(); void createReport() }}>
        <label>日志文件名<input value={log} onChange={event => setLog(event.target.value)} maxLength={160} required placeholder="access.jsonl" /></label>
        <button className="action-button" disabled={busy || !id.trim() || !repository.createDefenseReport}>生成离线防护报告</button>
      </form>
      {result && <div className="inline-actions"><p role="status">已处理 {result.eventCount} 条记录{result.truncated ? '，达到本次上限。' : '。'}</p><button className="action-button" onClick={() => onOpenReport(result.reportId)}>查看离线防护报告</button></div>}
    </section>
    {notice && <p role="status">{notice}</p>}
  </>
}
