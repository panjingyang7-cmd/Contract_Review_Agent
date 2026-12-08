<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api, errorText } from './api'

const emit = defineEmits<{ review: [id:string]; evaluation: [id:string] }>()
type Job = {id:string;kind:string;target_id:string;title:string;stage:string;status:string;attempts:number;created_at:string;updated_at:string;lease_expired:boolean;waiting_seconds:number|null;error:string|null}
type Snapshot = {summary:Record<string,number>;items:Job[];total:number;checked_at:string}
const snapshot = ref<Snapshot|null>(null), error = ref(''), loading = ref(false)
const status = ref(''), kind = ref(''), page = ref(1)
type Attempt={id:string;worker_id:string;status:string;started_at:string;completed_at:string|null;message:string|null}
const history=ref<Attempt[]>([]), historyJob=ref<Job|null>(null), historyPage=ref(1), historyTotal=ref(0), historyError=ref('')
const attemptLabels:Record<string,string>={processing:'执行中',completed:'已完成',failed:'失败',lost:'执行权失效'}
async function loadHistory(){
  if(!historyJob.value)return
  try{const {data}=await api.get(`/operations/jobs/${historyJob.value.id}/attempts`,{params:{offset:(historyPage.value-1)*20,limit:20}});history.value=data.items;historyTotal.value=data.total;historyError.value=''}
  catch(e){historyError.value=errorText(e)}
}
function showHistory(job:Job){historyJob.value=job;historyPage.value=1;history.value=[];historyTotal.value=0;loadHistory()}
const labels:Record<string,string> = {queued:'排队中',processing:'执行中',failed:'失败',completed:'完成'}
let timer:number|undefined, active = true, pending = false
async function load(){
  if(loading.value){pending=true;return}
  loading.value=true
  const filterKey=JSON.stringify([status.value,kind.value,page.value])
  try{
    const {data}=await api.get('/operations/jobs',{params:{status:status.value||undefined,kind:kind.value||undefined,offset:(page.value-1)*20,limit:20}})
    if(active&&filterKey===JSON.stringify([status.value,kind.value,page.value])){snapshot.value=data;error.value=''}
  }catch(e){if(active)error.value=errorText(e)}
  finally{loading.value=false;if(pending&&active){pending=false;load()}}
}
function filter(){page.value=1;load()}
function open(job:Job){if(job.kind==='review')emit('review',job.target_id);else emit('evaluation',job.target_id)}
function date(value:string){return new Date(value).toLocaleString()}
onMounted(()=>{load();timer=window.setInterval(load,5000)})
onUnmounted(()=>{active=false;window.clearInterval(timer)})
</script>

<template>
  <div class="row"><h2>后台任务概览</h2><el-button :loading="loading" @click="load">刷新</el-button></div>
  <p class="muted">展示本租户的审阅和评测任务，每 5 秒刷新。排队超过 2 分钟时请检查工作进程；租约过期后需由运行中的工作进程重新领取。</p>
  <el-alert v-if="error" type="error" :title="error" show-icon :closable="false"/>
  <template v-if="snapshot">
    <div class="monitor-stats"><article v-for="(label,key) in labels" :key="key"><span>{{label}}</span><strong>{{snapshot.summary[key]||0}}</strong></article></div>
    <el-alert v-if="snapshot.summary.long_waiting" type="warning" :title="`${snapshot.summary.long_waiting} 个任务排队超过 2 分钟，请检查工作进程是否运行。`" :closable="false"/>
    <el-alert v-if="snapshot.summary.expired" type="warning" :title="`${snapshot.summary.expired} 个任务租约已过期，等待工作进程重新领取。`" :closable="false"/>
    <p class="muted small">最近成功更新：{{date(snapshot.checked_at)}}。汇总为本租户全部任务数量；下方筛选只影响列表。</p>
  </template>
  <div class="row">
    <el-select v-model="status" aria-label="筛选任务状态" clearable placeholder="全部状态" style="width:150px" @change="filter"><el-option v-for="(label,key) in labels" :key="key" :value="key" :label="label"/></el-select>
    <el-select v-model="kind" aria-label="筛选任务类型" clearable placeholder="全部类型" style="width:150px" @change="filter"><el-option value="review" label="合同审阅"/><el-option value="evaluation" label="质量评测"/></el-select>
  </div>
  <el-table :data="snapshot?.items||[]" empty-text="当前筛选下暂无任务">
    <el-table-column label="任务" min-width="160"><template #default="{row}"><b>{{row.title}}</b><div class="muted small">{{row.kind==='review'?'合同审阅':'质量评测'}}</div></template></el-table-column>
    <el-table-column label="状态与阶段" min-width="170"><template #default="{row}"><el-tag>{{labels[row.status]||row.status}}</el-tag><div>{{row.stage}}</div><div v-if="row.lease_expired" class="muted">租约已过期</div><div v-if="row.waiting_seconds!==null" class="muted">已排队 {{row.waiting_seconds}} 秒</div><div v-if="row.error" class="muted">{{row.error}}</div></template></el-table-column>
    <el-table-column prop="attempts" label="领取次数" width="90"/>
    <el-table-column label="最后更新时间" min-width="160"><template #default="{row}">{{date(row.updated_at)}}</template></el-table-column>
    <el-table-column label="操作" width="110"><template #default="{row}"><el-button link type="primary" @click="open(row)">任务详情</el-button><el-button link @click="showHistory(row)">执行历史</el-button></template></el-table-column>
  </el-table>
  <el-pagination v-if="snapshot&&snapshot.total>20" v-model:current-page="page" :page-size="20" :total="snapshot.total" layout="prev,pager,next,total" @current-change="load"/>
  <div v-if="historyJob" class="finding">
    <div class="row"><h3>{{historyJob.title}} · 执行历史</h3><el-button @click="loadHistory">刷新</el-button><el-button @click="historyJob=null">关闭</el-button></div>
    <el-alert v-if="historyError" type="error" :title="historyError" :closable="false"/>
    <p class="muted">每次领取任务生成独立编号。旧版执行不会补记；已失去执行权的进程不能保存结果。</p>
    <el-table :data="history" empty-text="暂无执行历史"><el-table-column prop="id" label="执行编号" min-width="180"/><el-table-column label="状态" width="130"><template #default="{row}">{{attemptLabels[row.status]||row.status}}</template></el-table-column><el-table-column label="开始时间" min-width="160"><template #default="{row}">{{date(row.started_at)}}</template></el-table-column><el-table-column label="结束时间" min-width="160"><template #default="{row}">{{row.completed_at?date(row.completed_at):'—'}}</template></el-table-column><el-table-column prop="message" label="说明" min-width="150"/></el-table>
    <el-pagination v-model:current-page="historyPage" :total="historyTotal" :page-size="20" layout="prev,pager,next,total" @current-change="loadHistory"/>
  </div>
</template>
