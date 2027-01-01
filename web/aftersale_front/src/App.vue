<template>
  <div>
    <!-- 顶栏 -->
    <div class="topbar">
      <el-button text class="collapse-btn" :title="collapsed ? '展开菜单' : '收起菜单'" @click="toggleSide">
        <el-icon :size="16"><Expand v-if="collapsed" /><Fold v-else /></el-icon>
      </el-button>
      <div class="logo">AutoWork 售后</div>
      <div class="crumb">工作台 / 售后面板</div>
      <div style="flex:1"></div>
    </div>

    <div class="app">
      <!-- 侧边导航 -->
      <aside class="sidebar" :class="{ collapsed }">
        <div class="grp">售后</div>
        <div class="item on"><span class="t">记录与统计</span><span class="short">记</span></div>
        <div class="side-foot" v-if="!collapsed">周期模式 tue<br>只读，填写请使用autowork</div>
      </aside>

      <!-- 主内容 -->
      <main class="main">
        <div class="page-head">
          <h3>记录与统计</h3>
          <span class="sub">售后问题报告</span>
          <div style="flex:1"></div>
          <el-button size="small" @click="load()">刷新</el-button>
        </div>

        <!-- 筛选栏（置于 KPI 之上） -->
        <div class="filter-bar">
          <span class="lbl">周期</span>
          <el-select v-model="f.cycle_start" style="width:170px" clearable placeholder="全部周期" @change="reload">
            <el-option v-for="c in cycles" :key="c" :label="c" :value="c" />
          </el-select>
          <span class="lbl">类型</span>
          <el-select v-model="f.issue_type" style="width:140px" clearable placeholder="全部类型" @change="reload">
            <el-option v-for="t in issueTypes" :key="t" :label="t" :value="t" />
          </el-select>
          <span class="lbl">是否解决</span>
          <el-select v-model="f.resolved" style="width:100px" clearable placeholder="全部" @change="reload">
            <el-option label="是" value="是" /><el-option label="否" value="否" />
          </el-select>
          <span class="lbl">主动发起</span>
          <el-select v-model="f.is_initiative" style="width:100px" clearable placeholder="全部" @change="reload">
            <el-option label="是" value="是" /><el-option label="否" value="否" />
          </el-select>
          <span class="lbl">我们问题</span>
          <el-select v-model="f.is_our_problem" style="width:100px" clearable placeholder="全部" @change="reload">
            <el-option label="是" value="是" /><el-option label="否" value="否" />
          </el-select>
          <el-input v-model="f.keyword" placeholder="搜索" clearable
                    style="width:210px" @keyup.enter="reload" @clear="reload" />
        </div>

        <!-- KPI（跟随筛选条件变化） -->
        <div class="kpi-row">
          <div class="kpi a" @click="setKpi('all')">
            <div class="lab">售后总数</div>
            <div class="num a">{{ stats.total ?? '-' }}</div>
            <div class="sub">全库记录</div>
          </div>
          <div class="kpi g" @click="setKpi('unresolved')">
            <div class="lab">未解决</div>
            <div class="num r">{{ stats.unresolved ?? '-' }}</div>
            <div class="sub">待跟进:点击筛选</div>
          </div>
          <div class="kpi b" @click="setKpi('initiative')">
            <div class="lab">我们主动发起</div>
            <div class="num b">{{ stats.initiative ?? '-' }}</div>
            <div class="sub">点击筛选</div>
          </div>
          <div class="kpi y" @click="setKpi('our')">
            <div class="lab">我方问题</div>
            <div class="num y">{{ stats.our_problem ?? '-' }}</div>
            <div class="sub">点击筛选</div>
          </div>
        </div>

        <!-- 图表统计（ECharts，跟随当前筛选口径） -->
        <div class="charts-panel">
          <div class="charts-head">
            <b>图表统计</b>
            <span class="hint">跟随上方筛选条件</span>
            <div style="flex:1"></div>
            <el-switch v-model="chartsVisible" size="small" style="--el-switch-on-color: var(--accent)" />
          </div>
          <div v-show="chartsVisible" class="charts-grid">
            <div class="chart-card"><div class="c-title">地区分布</div><div ref="chartRegion" class="chart-box"></div></div>
            <div class="chart-card"><div class="c-title" ref="chartDailyTitle">每日售后量</div><div ref="chartDaily" class="chart-box"></div></div>
            <div class="chart-card"><div class="c-title">我方问题占比</div><div ref="chartOur" class="chart-box"></div></div>
            <div class="chart-card"><div class="c-title">问题类型分布</div><div ref="chartIssue" class="chart-box"></div></div>
            <!-- 自定义图表（二期 A） -->
            <div class="chart-card" style="grid-column:1 / -1">
              <div class="c-title">自定义图表
                <span style="font-weight:400;color:var(--td);margin-left:8px;font-size:11px">自由组合维度与度量</span>
              </div>
              <div class="cust-toolbar">
                <span class="lbl">维度</span>
                <el-select v-model="custom.dimension" size="small" style="width:120px">
                  <el-option v-for="(lbl, k) in DIMS" :key="k" :label="lbl" :value="k" />
                </el-select>
                <span class="lbl">度量</span>
                <el-select v-model="custom.measure" size="small" style="width:86px">
                  <el-option label="数量" value="count" /><el-option label="占比%" value="percent" />
                </el-select>
                <span class="lbl">图表</span>
                <el-select v-model="custom.chart" size="small" style="width:86px">
                  <el-option label="柱状" value="bar" /><el-option label="折线" value="line" />
                  <el-option label="饼图" value="pie" /><el-option label="环形" value="ring" />
                  <el-option label="横向" value="hbar" />
                </el-select>
                <span class="lbl">排序</span>
                <el-select v-model="custom.sort" size="small" style="width:90px">
                  <el-option label="值降序" value="value_desc" /><el-option label="值升序" value="value_asc" />
                </el-select>
                <span class="lbl">TOP</span>
                <el-input-number v-model="custom.limit" size="small" :min="5" :max="50" :step="5" style="width:100px" />
                <el-button size="small" type="primary" @click="saveView">保存视图</el-button>
                <el-select v-model="viewSel" size="small" placeholder="我的视图" style="width:150px" clearable @change="applyView">
                  <el-option v-for="(v, i) in views" :key="i" :label="v.name" :value="i" />
                </el-select>
                <el-button size="small" @click="delView">删除</el-button>
              </div>
              <div ref="chartCustom" class="chart-box"></div>
            </div>
          </div>
        </div>

        <!-- 批量条 -->
        <div class="batch-bar" v-if="selected.length">
          <el-checkbox v-model="allChecked" @change="toggleAll">全选本页</el-checkbox>
          <span>已选 <b>{{ selected.length }}</b> 项</span>
          <div style="flex:1"></div>
          <el-tag size="small" type="warning">批量操作请使用桌面端</el-tag>
          <el-button size="small" @click="selected = []">取消选择</el-button>
        </div>

        <!-- 表格 -->
        <div class="tbl-wrap">
          <el-table :data="rows" v-loading="loading" row-key="id" :height="tblH"
                    :row-class-name="rowClass" @selection-change="onSel"
                    @row-dblclick="openDetail" style="width:100%">
            <el-table-column type="selection" width="36" />
            <el-table-column label="填写时间" min-width="120">
              <template #default="{ row }">
                <div class="cell-t2">{{ row.created_at?.slice(5, 16) }}<span class="s">{{ row.creator }}</span></div>
              </template>
            </el-table-column>
            <el-table-column prop="occurred_at" label="发生时间" width="125" :formatter="fmtShort" />
            <el-table-column prop="issue_type" label="类型" width="90" />
            <el-table-column label="位置" min-width="190">
              <template #default="{ row }">
                <div class="cell-t2">{{ row.room_name }}<span class="s">{{ row.region }} · {{ row.table_no }}</span></div>
              </template>
            </el-table-column>
            <el-table-column prop="problem" label="问题" min-width="180" show-overflow-tooltip />
            <el-table-column prop="cause" label="发生原因" min-width="150" show-overflow-tooltip />
            <el-table-column prop="solution" label="解决方案" min-width="150" show-overflow-tooltip />
            <el-table-column label="解决" width="70" align="center">
              <template #default="{ row }">
                <span class="badge" :class="row.resolved === '是' ? 'ok' : 'no'">{{ row.resolved }}</span>
              </template>
            </el-table-column>
            <el-table-column label="我们问题" width="76" align="center">
              <template #default="{ row }">
                <span class="badge" :class="row.is_our_problem === '是' ? 'warn' : 'no'">{{ row.is_our_problem || '否' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="主动发起" width="76" align="center">
              <template #default="{ row }">
                <span class="badge" :class="row.is_initiative === '是' ? 'info' : 'no'">{{ row.is_initiative || '否' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="响应" min-width="120">
              <template #default="{ row }">
                <div class="cell-t2">{{ row.response_time }}<span class="s">{{ row.resolver }}</span></div>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="90" fixed="right">
              <template #default="{ row }">
                <el-button size="small" text type="primary" @click.stop="openDetail(row)">详情</el-button>
              </template>
            </el-table-column>
          </el-table>

          <div style="display:flex;align-items:center;padding:10px 14px;border-top:1px solid var(--border);font-size:12px;color:var(--ts);">
            <span>共 {{ total }} 条</span>
            <div style="flex:1"></div>
            <el-pagination background layout="prev, pager, next, sizes" :total="total"
                           v-model:current-page="f.page" :page-size="f.page_size"
                           :page-sizes="[50, 100, 200]" @current-change="load" @size-change="onSize" />
          </div>
        </div>
      </main>
    </div>

    <!-- 详情弹窗（只读） -->
    <el-dialog v-model="dlg.show" :title="`记录详情 #${dlg.row?.id ?? ''}`" width="720px">
      <div class="detail-grid" v-if="dlg.row">
        <div class="it"><span class="k">填写时间 / 填写人</span><span class="v">{{ dlg.row.created_at }} · {{ dlg.row.creator }}</span></div>
        <div class="it"><span class="k">发生时间</span><span class="v">{{ dlg.row.occurred_at || '—' }}</span></div>
        <div class="it"><span class="k">类型</span><span class="v">{{ dlg.row.issue_type || '—' }}</span></div>
        <div class="it"><span class="k">位置</span><span class="v">{{ dlg.row.room_name }} · {{ dlg.row.region }} · {{ dlg.row.table_no }}</span></div>
        <div class="it full"><span class="k">问题</span><span class="v">{{ dlg.row.problem || '—' }}</span></div>
        <div class="it full"><span class="k">发生原因</span><span class="v">{{ dlg.row.cause || '—' }}</span></div>
        <div class="it"><span class="k">是否解决</span><span class="v">{{ dlg.row.resolved || '—' }}</span></div>
        <div class="it"><span class="k">解决人</span><span class="v">{{ dlg.row.resolver || '—' }}</span></div>
        <div class="it"><span class="k">响应时间</span><span class="v">{{ dlg.row.response_time || '—' }}</span></div>
        <div class="it"><span class="k">我们主动发起</span><span class="v">{{ dlg.row.is_initiative || '否' }}</span></div>
        <div class="it"><span class="k">是否我们的问题</span><span class="v">{{ dlg.row.is_our_problem || '否' }}</span></div>
        <div class="it full"><span class="k">解决方案</span><span class="v">{{ dlg.row.solution || '—' }}</span></div>
      </div>
      <div class="readonly-tip">本版为只读查询站点；新增 / 编辑 / 删除 / 批量操作请在桌面端完成。</div>
      <template #footer>
        <el-button @click="dlg.show = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Fold, Expand } from '@element-plus/icons-vue'
import * as echarts from 'echarts'
import { fetchRecords, fetchCycleOptions, fetchCharts, fetchQuery } from './api'

// 侧边栏折叠（持久化；不用宽度过渡——过渡期间主区表格+图表每帧重排会卡顿，改为瞬时切换）
// 图表尺寸自适应统一由 chartRO（ResizeObserver）驱动，此处无需手动 resize
const collapsed = ref(localStorage.getItem('aftersale_sidebar_collapsed') === '1')
function toggleSide() {
  collapsed.value = !collapsed.value
  localStorage.setItem('aftersale_sidebar_collapsed', collapsed.value ? '1' : '0')
}

// 表格高度：按视口动态计算（桌面加长，手机按比例），并支持手机端抽屉侧栏
const isMobile = () => window.innerWidth < 768
const tblH = ref(760)
function calcTblH() {
  const h = window.innerHeight
  tblH.value = isMobile()
    ? Math.max(360, Math.round(h * 0.58))
    : Math.max(560, Math.min(920, h - 280))
}
function onWinResize() { calcTblH() }

const loading = ref(false)
const rows = ref([])
const total = ref(0)
const stats = reactive({ total: null, unresolved: null, initiative: null, our_problem: null })
const cycles = ref([])
const issueTypes = ['单杆视频', '重启主机', '重新调整相机标定', '遥控器没反应', '程序没了', '不能扫码', '识别不了', '记分牌显示不出来', '其他问题']

const f = reactive({ page: 1, page_size: 50, keyword: '', cycle_start: '', issue_type: '', resolved: '', is_initiative: '', is_our_problem: '' })
const selected = ref([])
const allChecked = ref(false)
const dlg = reactive({ show: false, row: null })

// ---- ECharts ----
const chartsVisible = ref(true)
const chartRegion = ref(null)
const chartDaily = ref(null)
const chartDailyTitle = ref(null)
const chartOur = ref(null)
const chartIssue = ref(null)
const chartCustom = ref(null)
let charts = []
const systemTheme = window.matchMedia('(prefers-color-scheme: dark)')
const chartTheme = () => systemTheme.matches ? 'dark' : 'default'
function applyTheme() {
  document.documentElement.classList.toggle('dark', systemTheme.matches)
  // 只换主题，保留图例选择和自定义图表，不重新请求数据。
  charts.forEach(({ inst }) => inst.setTheme(chartTheme()))
}
applyTheme()
systemTheme.addEventListener('change', applyTheme)

const DIMS = { region: '地区', issue_type: '问题类型', resolved: '是否解决', is_initiative: '主动发起', is_our_problem: '我方问题', table_no: '桌号', creator: '填写人', resolver: '解决人', day: '每天', week: '每周' }

// 自定义图表配置 + 视图持久化
const custom = reactive({ dimension: 'issue_type', measure: 'count', chart: 'bar', sort: 'value_desc', limit: 20 })
const views = ref([])
const viewSel = ref(null)
const VIEWS_KEY = 'aftersale_chart_views'
let queryTimer = null

function loadViews() {
  try { views.value = JSON.parse(localStorage.getItem(VIEWS_KEY) || '[]') } catch { views.value = [] }
}
function persistViews() { localStorage.setItem(VIEWS_KEY, JSON.stringify(views.value)) }
async function saveView() {
  const { value } = await ElMessageBox.prompt('为该自定义视图命名', '保存视图', { inputValue: `自定义 ${views.value.length + 1}` })
  views.value.push({ name: value || '未命名', config: { ...custom } })
  persistViews()
  viewSel.value = views.value.length - 1
  ElMessage.success('视图已保存')
}
function applyView(i) {
  if (i === null || i === undefined || !views.value[i]) return
  Object.assign(custom, views.value[i].config)
  loadCustom()
}
async function delView() {
  if (viewSel.value === null || viewSel.value === undefined) return
  views.value.splice(viewSel.value, 1)
  viewSel.value = null
  persistViews()
}

let chartRO = null
let chartROraf = 0

function initCharts() {
  charts = [
    { el: chartRegion.value, type: 'pie' },
    { el: chartDaily.value, type: 'bar' },
    { el: chartOur.value, type: 'ring' },
    { el: chartIssue.value, type: 'hbar' },
    { el: chartCustom.value, type: 'custom' },
  ].map(cfg => ({ ...cfg, inst: cfg.el ? echarts.init(cfg.el, chartTheme()) : null })).filter(c => c.inst)
  // 容器实际尺寸变化 → 统一驱动 resize（覆盖窗口缩放/侧栏折叠/面板开合所有场景）
  if (window.ResizeObserver) {
    chartRO = new ResizeObserver(() => {
      cancelAnimationFrame(chartROraf)
      chartROraf = requestAnimationFrame(resizeCharts) // rAF 合并，拖拽缩放时每帧最多一次
    })
    charts.forEach(c => chartRO.observe(c.el))
  }
}
function disposeCharts() {
  if (chartRO) { chartRO.disconnect(); chartRO = null }
  cancelAnimationFrame(chartROraf)
  charts.forEach(c => c.inst.dispose())
  charts = []
}
function resizeCharts() { charts.forEach(c => c.inst.resize()) }
watch(custom, () => {
  clearTimeout(queryTimer)
  queryTimer = setTimeout(loadCustom, 250) // 防抖
}, { deep: true })

// 每日售后量：长序列自动聚合（>60 天按周汇总，周后仍 >60 按月汇总），避免几百根柱子看不清
const pad2 = x => String(x).padStart(2, '0')
const fmtDate = d => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
function aggDaily(daily) {
  if (daily.length <= 60) return { pts: daily, gran: '' }
  const sumBy = (keyFn) => {
    const m = new Map()
    for (const { date, count } of daily) {
      const k = keyFn(new Date(date + 'T00:00:00'))
      m.set(k, (m.get(k) || 0) + count)
    }
    return [...m.entries()].map(([date, count]) => ({ date, count })).sort((a, b) => a.date < b.date ? -1 : 1)
  }
  // 周：以周一为周首
  const weekKey = d => { d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return fmtDate(d) }
  const weeks = sumBy(weekKey)
  if (weeks.length <= 60) return { pts: weeks, gran: '（按周汇总）' }
  const months = sumBy(d => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}`)
  return { pts: months, gran: '（按月汇总）' }
}

function renderCharts(d) {
  if (!charts.length) initCharts()
  // 1) 地区分布：top8 + 其他
  const top = d.region_dist.slice(0, 8)
  const rest = d.region_dist.slice(8).reduce((s, x) => s + x.value, 0)
  if (rest > 0) top.push({ name: '其他', value: rest })
  charts[0].inst.setOption({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'item' },
    legend: { bottom: 0, type: 'scroll', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 10 } },
    series: [{ type: 'pie', radius: ['38%', '62%'], center: ['50%', '44%'], avoidLabelOverlap: true,
      itemStyle: { borderRadius: 4, borderColor: 'transparent', borderWidth: 1 },
      label: { show: false }, emphasis: { label: { show: true, fontSize: 12, fontWeight: 600 } },
      data: top }],
  })
  // 2) 每日售后量（长序列自动聚合：周/月汇总，标题提示粒度）
  const agg = aggDaily(d.daily)
  if (chartDailyTitle.value) chartDailyTitle.value.textContent = '每日售后量' + agg.gran
  const isMo = agg.gran === '（按月汇总）'
  charts[1].inst.setOption({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    grid: { left: 34, right: 10, top: 18, bottom: 24 },
    xAxis: { type: 'category', data: agg.pts.map(x => isMo ? x.date : x.date.slice(5)),
      axisLabel: { fontSize: 10, rotate: agg.gran ? 30 : 0 } },
    yAxis: { type: 'value', minInterval: 1, axisLabel: { fontSize: 10 } },
    series: [{ type: 'bar', data: agg.pts.map(x => x.count), barMaxWidth: 22 }],
  })
  // 3) 我方问题占比（环形）
  const y = d.our_problem.yes ?? 0, n = d.our_problem.no ?? 0
  charts[2].inst.setOption({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' },
    color: ['#c98a2d', 'rgba(128,128,128,.25)'],
    graphic: { type: 'text', left: 'center', top: '38%', style: { text: `${y}`, fontSize: 22, fontWeight: 700, fill: '#c98a2d', textAlign: 'center' } },
    series: [{ type: 'pie', radius: ['58%', '78%'], center: ['50%', '44%'], silent: true,
      label: { show: false }, data: [
        { name: '我方问题', value: y },
        { name: '非我方问题', value: n },
      ] }],
  })
  // 4) 问题类型分布（横向柱状）
  const it = d.issue_type_dist.slice(0, 10)
  charts[3].inst.setOption({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    grid: { left: 80, right: 24, top: 10, bottom: 20 },
    xAxis: { type: 'value', minInterval: 1, axisLabel: { fontSize: 10 } },
    yAxis: { type: 'category', data: it.map(x => x.name).reverse(), axisLabel: { fontSize: 10, width: 66, overflow: 'truncate' } },
    series: [{ type: 'bar', data: it.map(x => x.value).reverse(), barMaxWidth: 16 }],
  })
}
async function loadCharts() {
  try {
    const d = await fetchCharts({
      cycle_start: f.cycle_start, issue_type: f.issue_type, resolved: f.resolved,
      is_initiative: f.is_initiative, is_our_problem: f.is_our_problem,
    })
    renderCharts(d)
  } catch { /* 图表失败不阻断列表 */ }
}

// ---- 自定义图表渲染（通用配置 → ECharts option） ----
function customOption(d) {
  const isPie = d.chart === 'pie' || d.chart === 'ring'
  const isHbar = d.chart === 'hbar'
  const fmt = d.measure === 'percent' ? '{b}: {c}%' : '{b}: {c}'
  if (isPie) {
    return {
      tooltip: { trigger: 'item', formatter: d.measure === 'percent' ? '{b}: {c}% ({d}%)' : '{b}: {c} ({d}%)' },
      legend: { bottom: 0, type: 'scroll', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 10 } },
      series: [{
        type: 'pie', radius: d.chart === 'ring' ? ['40%', '64%'] : '66%', center: ['50%', '44%'],
        itemStyle: { borderRadius: 4, borderColor: 'transparent', borderWidth: 1 },
        label: { show: false }, data: d.columns.map(x => ({ name: x.name, value: d.measure === 'percent' ? x.percent : x.value })),
      }],
    }
  }
  const cats = d.columns.map(x => x.name)
  const vals = d.columns.map(x => d.measure === 'percent' ? x.percent : x.value)
  return {
    tooltip: { trigger: 'axis', axisPointer: { type: isHbar ? 'shadow' : 'shadow' }, formatter: p => {
      const it = p[0]; const raw = d.columns[it.dataIndex]
      return `${it.name}<br/>${raw.value}${d.measure === 'percent' ? `（${raw.percent}%）` : ''}`
    } },
    grid: isHbar ? { left: 86, right: 20, top: 12, bottom: 20 } : { left: 36, right: 16, top: 16, bottom: 26 },
    xAxis: isHbar
      ? { type: 'value', minInterval: 1, axisLabel: { fontSize: 10 } }
      : { type: 'category', data: cats, axisLabel: { fontSize: 10, interval: 0, rotate: cats.length > 8 ? 24 : 0 } },
    yAxis: isHbar
      ? { type: 'category', data: [...cats].reverse(), axisLabel: { fontSize: 10, width: 72, overflow: 'truncate' } }
      : { type: 'value', minInterval: 1, axisLabel: { fontSize: 10 } },
    series: [{
      type: d.chart === 'line' ? 'line' : 'bar',
      data: isHbar ? [...vals].reverse() : vals,
      barMaxWidth: 18, smooth: d.chart === 'line',
      areaStyle: d.chart === 'line' ? { opacity: 0.08 } : undefined,
    }],
  }
}
async function loadCustom() {
  if (!charts.length) initCharts()
  const c = charts.find(x => x.type === 'custom')
  if (!c) return
  try {
    const d = await fetchQuery({
      ...custom,
      filter: { cycle_start: f.cycle_start, issue_type: f.issue_type, resolved: f.resolved,
                is_initiative: f.is_initiative, is_our_problem: f.is_our_problem },
    })
    c.inst.setOption({ backgroundColor: 'transparent', ...customOption(d) }, true)
  } catch { /* 配置错误不阻断 */ }
}

function fmtShort(_r, _c, v) { return v ? String(v).slice(5, 16) : '—' }
function rowClass({ row }) { return row.is_important ? 'imp-row' : '' }

function setKpi(k) {
  f.resolved = k === 'unresolved' ? '否' : ''
  f.is_initiative = k === 'initiative' ? '是' : ''
  f.is_our_problem = k === 'our' ? '是' : ''
  if (k === 'all') { f.resolved = ''; f.is_initiative = ''; f.is_our_problem = '' }
  reload()
}

function reload() { f.page = 1; load(); loadCharts(); loadCustom() }
function onSize() { f.page = 1; load() }

async function load() {
  loading.value = true
  try {
    const d = await fetchRecords({ ...f })
    rows.value = d.rows
    total.value = d.total
    Object.assign(stats, d.stats) // KPI 跟随筛选条件变化
  } catch (e) {
    ElMessage.error('加载失败：' + (e?.message || e))
  } finally {
    loading.value = false
  }
}

function onSel(sel) { selected.value = sel }
function toggleAll(v) {
  rows.value.forEach(r => { r._checked = v })
}
function openDetail(row) { dlg.row = row; dlg.show = true }

onMounted(async () => {
  try { cycles.value = (await fetchCycleOptions())?.options || [] } catch { /* ignore */ }
  loadViews()
  if (isMobile()) collapsed.value = true // 手机端默认收起抽屉菜单
  calcTblH()
  await nextTick()
  initCharts()
  window.addEventListener('resize', onWinResize)
  load()
  loadCharts()
  loadCustom()
})

onBeforeUnmount(() => {
  systemTheme.removeEventListener('change', applyTheme)
  window.removeEventListener('resize', onWinResize)
  disposeCharts()
})
</script>
