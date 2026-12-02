import React, { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Card, Col, DatePicker, Descriptions, Input, Layout, Modal,
  Row, Select, Space, Spin, Table, Tabs, Tag, Timeline, Typography, message,
} from 'antd'
import { CheckCircleOutlined, CloseCircleOutlined, ReloadOutlined, ThunderboltOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'

const { Header, Content } = Layout
const { Text, Title } = Typography

// ---- 差错类型/状态的展示映射 ----
// 差错类型码表(与后端 dicts.py 同构): 1=短款...7=分润重复
const DIFF_TYPE_TABLE = {
  1: ['短款', 'volcano'],
  2: ['长款', 'green'],
  3: ['状态不一致', 'orange'],
  4: ['手续费差异', 'red'],
  5: ['分润未冲回', 'purple'],
  6: ['分润未入账', 'geekblue'],
  7: ['分润重复', 'default'],
}
// LLM 归因根因(英文契约) → 中文
const ROOT_CAUSE_LABEL = {
  CUT_OFF_TIME_OFFSET: '日切时点差(伪短款)',
  CHANNEL_MISSING: '通道账单缺失/漏发',
  ORDER_NOT_FOUND: '查单无此单(疑似异常交易)',
  INTERNAL_MISSING_ORDER: '内部掉单',
  NOTIFY_LOST: '状态通知丢失',
  PROFIT_JOB_MISSED: '分润任务漏跑',
  PROFIT_REVERSAL_FAILED: '冲正任务失败',
  OTHER: '其他',
}
// 码表(与后端 checkbill/dicts.py 同构): 等级 9 级制, 状态 3 级
const RISK_TABLE = {
  1: ['低', 'green'], 2: ['低中', 'green'], 3: ['中', 'orange'], 4: ['中高', 'orange'],
  5: ['高', 'volcano'], 6: ['极高', 'volcano'], 7: ['严重', 'red'], 8: ['非常严重', 'red'],
  9: ['无法挽回', 'red'],
}
const STATUS_TABLE = { 1: ['待处理', 'gold'], 2: ['已闭环', 'green'], 3: ['已升级人工', 'red'] }
// LLM 归因报告内的英文等级 → 码表编码(现行映射: LOW→1 MEDIUM→3 HIGH→5)
const EN_RISK_CODE = { LOW: 1, MEDIUM: 3, HIGH: 5 }
const riskTag = (code) => {
  const [label, color] = RISK_TABLE[code] || ['未知', 'default']
  return <Tag color={color}>{code}-{label}</Tag>
}
const statusTag = (code, label) => {
  const color = (STATUS_TABLE[code] || ['未知', 'default'])[1]
  return <Tag color={color}>{code}-{label}</Tag>
}
const SUGGESTION_LABEL = {
  SETTLE_PROFIT: '分润补入账', CREATE_INTERNAL_ORDER: '补单+补分润',
  FIX_INTERNAL_STATUS: '修正内部状态', REVERSE_PROFIT: '分润冲回',
  DEFER_NEXT_BATCH: '顺延批次', ESCALATE_MANUAL: '升级人工',
}

// 错误信息格式化: FastAPI 422 的 detail 是数组(校验错误列表), 其余多为字符串/对象
function formatApiError(detail, status) {
  if (Array.isArray(detail)) {
    return detail.map((d) => `${(d.loc || []).join('.')}: ${d.msg}`).join('; ')
  }
  if (detail && typeof detail === 'object') return JSON.stringify(detail)
  return detail || `HTTP ${status}`
}

async function api(path, options = {}) {
  const { headers: extraHeaders, ...rest } = options
  const headers = { 'Content-Type': 'application/json', ...extraHeaders }
  const key = localStorage.getItem('cb_api_key')
  if (key) headers['X-API-Key'] = key  // 生产鉴权(CHECKBILL_API_KEY 启用后必带)
  let resp
  try {
    resp = await fetch(`/api${path}`, { ...rest, headers })  // 展开放前, headers 不被覆盖
  } catch (e) {
    throw new Error(`无法连接服务(网络错误或服务未启动)`)
  }
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}))
    throw new Error(formatApiError(body.detail, resp.status))
  }
  return resp.json()
}

// 金额千分位(账务展示规范)
const fmtAmt = (v) => (v === null || v === undefined || v === ''
  ? '—'
  : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }))

export default function App() {
  const [diffs, setDiffs] = useState([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(12)
  const [loading, setLoading] = useState(false)
  const [statusFilter, setStatusFilter] = useState(null)
  const [typeFilter, setTypeFilter] = useState(null)
  const [batches, setBatches] = useState([])
  const [batchesLoading, setBatchesLoading] = useState(false)
  const [deferredRows, setDeferredRows] = useState([])
  const [deferredLoading, setDeferredLoading] = useState(false)
  const [selected, setSelected] = useState(null)
  const [timeline, setTimeline] = useState(null)
  const [timelineLoading, setTimelineLoading] = useState(false)
  const [txns, setTxns] = useState(null)  // 两侧流水对比
  const [busy, setBusy] = useState(false)
  const [rejectOpen, setRejectOpen] = useState(false)
  const [rejectReason, setRejectReason] = useState('')
  const [settleDate, setSettleDate] = useState(dayjs('2026-06-06'))

  const loadDiffs = useCallback(async (p = page, ps = pageSize) => {
    // 防御: onClick 直接绑定会把 MouseEvent 当首参传入, 这里强制收敛为整数
    const pn = Number.isInteger(Number(p)) && Number(p) >= 1 ? Number(p) : page
    const psn = Number.isInteger(Number(ps)) && Number(ps) >= 1 ? Number(ps) : pageSize
    setLoading(true)
    try {
      const qs = new URLSearchParams({ page: String(pn), page_size: String(psn) })
      if (statusFilter) qs.set('status', statusFilter)
      if (typeFilter) qs.set('diff_type', typeFilter)
      const data = await api(`/diffs?${qs}`)
      setDiffs(data.items)
      setTotal(data.total)
    } catch (e) { message.error(`差错池加载失败: ${e.message}`) }
    setLoading(false)
  }, [page, pageSize, statusFilter, typeFilter])

  const loadBatches = useCallback(async () => {
    setBatchesLoading(true)
    try { setBatches(await api('/batches')) }
    catch (e) { message.error(`批次概览加载失败: ${e.message}`) }
    setBatchesLoading(false)
  }, [])

  const loadDeferred = useCallback(async () => {
    setDeferredLoading(true)
    try { setDeferredRows(await api('/deferred')) }
    catch (e) { message.error(`顺延台账加载失败: ${e.message}`) }
    setDeferredLoading(false)
  }, [])

  const loadTxns = useCallback(async (id) => {
    try { setTxns(await api(`/diffs/${id}/transactions`)) }
    catch (e) { setTxns(null) }
  }, [])

  const loadTimeline = useCallback(async (id) => {
    setTimelineLoading(true)
    try { setTimeline(await api(`/diffs/${id}/timeline`)) }
    catch (e) { message.error(`时间线加载失败: ${e.message}`) }
    setTimelineLoading(false)
  }, [])

  // 筛选变化回到第 1 页(依赖 filters 而非 loadDiffs——loadDiffs 随 page 变化,
  // 否则翻页后 effect 会把用户拉回第 1 页并双重请求)
  useEffect(() => { loadDiffs(1, pageSize) }, [statusFilter, typeFilter])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { loadBatches() }, [loadBatches])
  useEffect(() => { loadDeferred() }, [loadDeferred])
  useEffect(() => { if (selected) { loadTimeline(selected.id); loadTxns(selected.id) } }, [selected, loadTimeline, loadTxns])

  // 生产形态: 对账异步化(提交任务 → 轮询状态), 避免大批次 HTTP 超时
  const runRecon = async () => {
    setBusy(true)
    const hide = message.loading({ content: '日终对账执行中...', key: 'recon', duration: 0 })
    try {
      const { task_id } = await api('/recon/run', {
        method: 'POST',
        body: JSON.stringify({ channel: 'BANK_A', settle_date: settleDate.format('YYYY-MM-DD') }),
      })
      for (;;) {
        // eslint-disable-next-line no-await-in-loop
        await new Promise((r) => setTimeout(r, 1200))
        // eslint-disable-next-line no-await-in-loop
        const t = await api(`/recon/tasks/${task_id}`)
        if (t.status === 'running') continue
        if (t.status === 'done') {
          message.success({ content: `批次对账完成, 入池 ${t.result.pool_count} 笔`, key: 'recon' })
        } else {
          message.error({ content: `对账失败: ${t.error}`, key: 'recon' })
        }
        break
      }
      loadDiffs()
      loadBatches()
      loadDeferred()
    } catch (e) { message.error({ content: `对账失败: ${e.message}`, key: 'recon' }) }
    setBusy(false)
  }

  const investigate = async (id) => {
    setBusy(true)
    message.loading({ content: 'Agent 归因中(查证+推理约 1 分钟)...', key: `inv${id}`, duration: 0 })
    try {
      const t = await api(`/diffs/${id}/investigate`, { method: 'POST' })
      message.success({ content: t.pending ? '归因完成, 等待审批' : '归因并处置完成', key: `inv${id}` })
      loadDiffs()
      loadBatches()
      loadDeferred()
      if (selected?.id === id) { loadTimeline(id); loadTxns(id) }
    } catch (e) {
      message.error({ content: `归因失败: ${e.message}`, key: `inv${id}` })
    }
    setBusy(false)
  }

  const decide = async (id, action, reason = '') => {
    setBusy(true)
    try {
      const t = await api(`/diffs/${id}/${action.toLowerCase()}`, {
        method: 'POST',
        body: JSON.stringify(action === 'REJECT'
          ? { operator: 'web_ops', reason }
          : { operator: 'web_ops' }),
      })
      message.success(action === 'APPROVE' ? '已通过并执行处置' : '已驳回, Agent 重新归因')
      setRejectOpen(false)
      loadDiffs()
      loadBatches()
      setTimeline(t)
    } catch (e) { message.error(`审批失败: ${e.message}`) }
    setBusy(false)
  }

  const columns = [
    { title: 'ID', dataIndex: 'id', width: 44 },
    {
      title: '类型', dataIndex: 'diff_type', width: 92,
      render: (v, r) => {
        const [label, color] = DIFF_TYPE_TABLE[v] || [r.diff_type_label, 'default']
        return <Tag color={color}>{label}</Tag>
      },
    },
    { title: '单据', dataIndex: 'order_no', width: 118, render: (v, r) => v || r.channel_order_no },
    { title: '金额', dataIndex: 'amount', width: 96, align: 'right', render: fmtAmt },
    // 清结算双日期: 交易时间(业务发生) + 清算日(批次归属), 对账排查必备
    {
      title: '交易时间', dataIndex: 'trade_time', width: 118,
      render: (v) => (v ? dayjs(v).format('MM-DD HH:mm') : <Text type="secondary">—</Text>),
      sorter: (a, b) => (a.trade_time || '').localeCompare(b.trade_time || ''),
    },
    {
      title: '清算日', dataIndex: 'settle_date', width: 84,
      render: (v) => (v ? dayjs(v).format('MM-DD') : '—'),
    },
    { title: '等级', dataIndex: 'risk_code', width: 88, render: (v) => riskTag(v), sorter: (a, b) => a.risk_code - b.risk_code },
    {
      title: '状态', dataIndex: 'status_code', width: 104,
      render: (v, r) => statusTag(v, r.status_label),
    },
    {
      title: '操作', width: 118, fixed: 'right',
      render: (_, r) => (
        <Space>
          <Button size="small" onClick={() => setSelected(r)}>详情</Button>
          {r.status === 1 && (
            <Button size="small" type="primary" ghost icon={<ThunderboltOutlined />}
              disabled={busy} onClick={() => investigate(r.id)}>归因</Button>
          )}
        </Space>
      ),
    },
  ]

  const batchColumns = [
    { title: '清算日', dataIndex: 'settle_date', width: 90, render: (v) => dayjs(v).format('YYYY-MM-DD') },
    { title: '通道', dataIndex: 'channel_code', width: 76 },
    { title: '内部笔数', dataIndex: 'internal_count', width: 84, align: 'right' },
    { title: '通道笔数', dataIndex: 'channel_count', width: 84, align: 'right' },
    { title: '匹配', dataIndex: 'matched_count', width: 70, align: 'right' },
    { title: '尾差', dataIndex: 'tail_diff_count', width: 64, align: 'right' },
    { title: '顺延', dataIndex: 'deferred_count', width: 64, align: 'right' },
    {
      title: '入池', dataIndex: 'pool_count', width: 64, align: 'right',
      render: (v) => (v > 0 ? <Text type="danger">{v}</Text> : v),
    },
    { title: '内部净额', dataIndex: 'internal_net', width: 110, align: 'right' },
    { title: '通道净额', dataIndex: 'channel_net', width: 110, align: 'right' },
    {
      title: '批次状态', dataIndex: 'status_label', width: 92,
      render: (v, r) => <Tag color={r.status === 3 ? 'volcano' : 'green'}>{r.status}-{v}</Tag>,
    },
    {
      title: '轧差', key: 'gap', width: 100, align: 'right',
      render: (_, r) => {
        const gap = Number(r.internal_net) - Number(r.channel_net)
        return gap === 0 ? <Text type="success">平</Text>
          : <Text type={Math.abs(gap) < 0.05 ? 'secondary' : 'warning'}>{gap.toFixed(2)}</Text>
      },
    },
  ]

  const report = timeline?.report
  const execution = timeline?.execution_record

  // 生产要求: 差错池导出 CSV(按当前筛选, 上限 1000 条)
  const exportCsv = async () => {
    try {
      const qs = new URLSearchParams({ page: '1', page_size: '100' })
      if (statusFilter) qs.set('status', statusFilter)
      if (typeFilter) qs.set('diff_type', typeFilter)
      const data = await api(`/diffs?${qs}`)
      const header = ['ID', '类型', '通道', '清算日', '交易时间', '订单号', '通道流水号', '金额', '等级', '状态', '描述']
      const rows = data.items.map((r) => [
        r.id, r.diff_type_label, r.channel_code || '', r.settle_date || '',
        r.trade_time ? dayjs(r.trade_time).format('YYYY-MM-DD HH:mm:ss') : '',
        r.order_no || '', r.channel_order_no || '', r.amount,
        `${r.risk_code}-${r.risk_label}`, r.status_label, (r.description || '').replaceAll(',', '，'),
      ])
      const csv = '\uFEFF' + [header, ...rows].map((r) => r.join(',')).join('\n')
      const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
      const a = document.createElement('a')
      a.href = url
      a.download = `差错池导出_${dayjs().format('YYYYMMDD_HHmm')}.csv`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e) { message.error(`导出失败: ${e.message}`) }
  }

  const DEFER_STATUS = { 1: ['待核销', 'gold'], 2: ['已核销', 'green'], 3: ['已转真短款', 'volcano'] }

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Header style={{ background: '#001529', color: '#fff', display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <Title level={4} style={{ color: '#fff', margin: 0 }}>清结算差错治理工作台</Title>
        <Space>
          <DatePicker value={settleDate} onChange={setSettleDate} allowClear={false} />
          <Button icon={<ReloadOutlined />} loading={busy} onClick={runRecon}>触发日终对账</Button>
          <Button icon={<ReloadOutlined />} onClick={() => loadDiffs()}>刷新</Button>
        </Space>
      </Header>
      <Content style={{ padding: 16 }}>
        <Tabs
          defaultActiveKey="pool"
          items={[
            {
              key: 'pool',
              label: `差错池 (${total})`,
              children: (
                <Row>
                  <Col span={11} style={{ paddingRight: 12 }}>
                    <Card
                      size="small"
                      title="差错单列表"
                      extra={
                        <Space size={8}>
                          <Select
                            size="small" style={{ width: 96 }} allowClear placeholder="状态"
                            value={statusFilter} onChange={setStatusFilter}
                            options={[{ value: 1, label: '待处理' }, { value: 2, label: '已闭环' }]}
                          />
                          <Select
                            size="small" style={{ width: 112 }} allowClear placeholder="类型"
                            value={typeFilter} onChange={setTypeFilter}
                            options={Object.entries(DIFF_TYPE_TABLE).map(([code, [label]]) => ({ value: Number(code), label }))}
                          />
                          <Button size="small" onClick={exportCsv}>导出</Button>
                        </Space>
                      }
                    >
                      <Table
                        rowKey="id" size="small" loading={loading} scroll={{ x: 900 }}
                        columns={columns} dataSource={diffs}
                        pagination={{
                          current: page, pageSize, total, showSizeChanger: true, showTotal: (t) => `共 ${t} 条`,
                          onChange: (p, ps) => { setPage(p); setPageSize(ps); loadDiffs(p, ps) },
                        }}
                        rowClassName={(r) => (selected?.id === r.id ? 'ant-table-row-selected' : '')}
                        onRow={(r) => ({ onClick: () => setSelected(r) })}
                      />
                    </Card>
                  </Col>
                  <Col span={13}>
                    <Card title={selected ? `差错单 #${selected.id} 推理时间线` : '推理时间线'} size="small">
              {!selected && <Alert type="info" showIcon message="点击左侧差错单查看 AI 归因过程" />}
              {selected && timelineLoading && <div style={{ textAlign: 'center', padding: 40 }}><Spin /></div>}
              {selected && !timelineLoading && timeline && (
                <Space direction="vertical" style={{ width: '100%' }} size={12}>
                  <Descriptions size="small" column={3} bordered>
                    <Descriptions.Item label="金额">{selected.amount}</Descriptions.Item>
                    <Descriptions.Item label="等级">{riskTag(selected.risk_code)}</Descriptions.Item>
                    <Descriptions.Item label="状态">
                      {timeline.pending
                        ? <Space size={4}>{statusTag(1, '待处理')}<Tag color="gold">待审批</Tag></Space>
                        : statusTag(selected.status_code, selected.status_label)}
                    </Descriptions.Item>
                    <Descriptions.Item label="交易时间">
                      {selected.trade_time ? dayjs(selected.trade_time).format('YYYY-MM-DD HH:mm:ss') : '—'}
                    </Descriptions.Item>
                    <Descriptions.Item label="清算日">
                      {selected.settle_date || '—'}
                    </Descriptions.Item>
                    <Descriptions.Item label="通道">{selected.channel_code || '—'}</Descriptions.Item>
                    <Descriptions.Item label="订单号" span={selected.order_no && selected.channel_order_no ? 1 : 3}>
                      {selected.order_no || '—'}
                    </Descriptions.Item>
                    <Descriptions.Item label="通道流水号" span={selected.order_no && selected.channel_order_no ? 2 : 0}>
                      {selected.channel_order_no || ''}
                    </Descriptions.Item>
                  </Descriptions>

                  {txns && (txns.internal.length > 0 || txns.channel.length > 0) && (
                    <Card type="inner" size="small" title="两侧原始流水对比(人工复核)">
                      <Row gutter={8}>
                        <Col span={12}>
                          <Text strong>内部流水(账面)</Text>
                          <Table
                            rowKey={(r) => `${r.order_no}-${r.trade_time}`} size="small"
                            dataSource={txns.internal} pagination={false} style={{ marginTop: 4 }}
                            columns={[
                              { title: '订单', dataIndex: 'order_no', ellipsis: true },
                              { title: '类型', dataIndex: 'business_type', width: 52 },
                              { title: '金额', dataIndex: 'amount', width: 76, align: 'right', render: fmtAmt },
                              { title: '手续费', dataIndex: 'fee', width: 68, align: 'right', render: fmtAmt },
                              { title: '状态', dataIndex: 'status', width: 56 },
                            ]}
                          />
                        </Col>
                        <Col span={12}>
                          <Text strong>通道账单(实际)</Text>
                          <Table
                            rowKey={(r) => `${r.channel_order_no}-${r.settle_date}`} size="small"
                            dataSource={txns.channel} pagination={false} style={{ marginTop: 4 }}
                            columns={[
                              { title: '流水', dataIndex: 'channel_order_no', ellipsis: true },
                              { title: '类型', dataIndex: 'business_type', width: 52 },
                              { title: '金额', dataIndex: 'amount', width: 76, align: 'right', render: fmtAmt },
                              { title: '手续费', dataIndex: 'fee', width: 68, align: 'right', render: fmtAmt },
                              { title: '状态', dataIndex: 'status', width: 56 },
                            ]}
                          />
                        </Col>
                      </Row>
                    </Card>
                  )}

                  {report && (
                    <Card type="inner" size="small" title="归因报告(AI)">
                      <p><Text strong>根因:</Text> {ROOT_CAUSE_LABEL[report.root_cause] || report.root_cause}
                        <span style={{ marginLeft: 8 }}>{riskTag(EN_RISK_CODE[report.risk_level] || 3)}</span>
                        <Tag>置信度 {report.confidence}</Tag></p>
                      <p><Text strong>建议动作:</Text> <Tag color="blue">{SUGGESTION_LABEL[report.suggestion] || report.suggestion}</Tag>
                        <Text type="secondary">{report.policy_ref}</Text></p>
                      <p><Text strong>摘要:</Text> {report.summary}</p>
                      <Text strong>证据链:</Text>
                      <Timeline style={{ marginTop: 8 }} items={
                        (timeline.evidence || []).map((e) => {
                          if (e.startsWith('[EXECUTE]')) {
                            return { color: 'green', children: <Text type="success">{e}</Text> }
                          }
                          const m = e.match(/^\[(.+?)\]/)
                          return {
                            color: 'blue',
                            children: (
                              <>
                                {m && <Tag>{m[1]}</Tag>}
                                <Text style={{ whiteSpace: 'pre-wrap' }}>{e.replace(/^\[.+?\]\s*/, '')}</Text>
                              </>
                            ),
                          }
                        })
                      } />
                    </Card>
                  )}

                  {execution?.actions && (
                    <Card type="inner" size="small" title={`处置留痕(执行人: ${execution.approval_operator})`}>
                      <Timeline items={execution.actions.map((a) => ({ color: 'green', children: a }))} />
                      <Text type="secondary">执行时间: {execution.executed_at}</Text>
                    </Card>
                  )}

                  {timeline.pending && report && (
                    <Alert
                      type="warning" showIcon
                      icon={<ThunderboltOutlined />}
                      message="审批卡点: AI 建议需要人工确认"
                      description={
                        <Space direction="vertical" style={{ width: '100%' }}>
                          <span>{report.summary}</span>
                          <Space>
                            <Button type="primary" icon={<CheckCircleOutlined />} loading={busy}
                              onClick={() => decide(selected.id, 'APPROVE')}>通过并执行</Button>
                            <Button danger icon={<CloseCircleOutlined />} loading={busy}
                              onClick={() => setRejectOpen(true)}>驳回重查</Button>
                          </Space>
                        </Space>
                      }
                    />
                  )}
                  {selected.retry_count > 0 && <Alert type="info" showIcon message={`该单已被驳回 ${selected.retry_count} 次, 当前为重新归因结果`} />}
                </Space>
              )}
            </Card>
          </Col>
        </Row>
              ),
            },
            {
              key: 'batches',
              label: '批次概览(清结算)',
              children: (
                <Card size="small" title="批次对账汇总" extra={<Button size="small" icon={<ReloadOutlined />} onClick={loadBatches}>刷新</Button>}>
                  <Table
                    rowKey={(r) => `${r.channel_code}-${r.settle_date}`}
                    size="small" loading={batchesLoading}
                    columns={batchColumns} dataSource={batches}
                    pagination={false}
                  />
                  <Alert
                    style={{ marginTop: 12 }} type="info" showIcon
                    message="批次口径: 清算日 = 交易日(节假日顺延); 日切窗口(23:00-23:30)缺单挂顺延台账, 次日批次核销"
                  />
                </Card>
              ),
            },
            {
              key: 'deferred',
              label: `顺延台账 (${deferredRows.filter((r) => r.status === 1).length} 待核销)`,
              children: (
                <Card
                  size="small" title="日切容差缺单 · 暂挂与核销记录"
                  extra={<Button size="small" icon={<ReloadOutlined />} onClick={loadDeferred}>刷新</Button>}
                >
                  <Table
                    rowKey="id" size="small" loading={deferredLoading}
                    dataSource={deferredRows} pagination={false}
                    columns={[
                      { title: '清算日', dataIndex: 'settle_date', width: 96, render: (v) => dayjs(v).format('YYYY-MM-DD') },
                      { title: '核销批次', dataIndex: 'defer_to_date', width: 96, render: (v) => dayjs(v).format('YYYY-MM-DD') },
                      { title: '通道', dataIndex: 'channel_code', width: 76 },
                      { title: '订单号', dataIndex: 'order_no', width: 130 },
                      { title: '通道流水', dataIndex: 'channel_order_no', width: 120 },
                      { title: '金额', dataIndex: 'amount', width: 100, align: 'right', render: fmtAmt },
                      { title: '交易时间', dataIndex: 'trade_time', width: 120, render: (v) => dayjs(v).format('MM-DD HH:mm') },
                      { title: '挂起时间', dataIndex: 'created_at', width: 150, render: (v) => dayjs(v).format('MM-DD HH:mm:ss') },
                      { title: '核销时间', dataIndex: 'resolved_at', width: 150, render: (v) => (v ? dayjs(v).format('MM-DD HH:mm:ss') : '—') },
                      {
                        title: '状态', dataIndex: 'status_label', width: 110,
                        render: (v, r) => {
                          const [label, color] = DEFER_STATUS[r.status] || [v, 'default']
                          return <Tag color={color}>{label}</Tag>
                        },
                      },
                    ]}
                  />
                </Card>
              ),
            },
          ]}
        />
      </Content>

      <Modal
        title={`驳回差错单 #${selected?.id}`} open={rejectOpen}
        onCancel={() => setRejectOpen(false)}
        onOk={() => {
          if (!rejectReason.trim()) { message.warning('请填写驳回原因'); return }
          decide(selected.id, 'REJECT', rejectReason)
        }}
        okText="驳回" cancelText="取消" okButtonProps={{ danger: true, loading: busy }}
      >
        <Input.TextArea
          rows={3} value={rejectReason} onChange={(e) => setRejectReason(e.target.value)}
          placeholder="驳回原因将回传给 Agent, 引导其补充查证、修正结论"
        />
      </Modal>
    </Layout>
  )
}
