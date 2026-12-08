<script setup lang="ts">
import { computed,ref,watch } from 'vue'
import { api,errorText } from './api'
import RuntimeMetrics from './RuntimeMetrics.vue'
import type { Telemetry } from './measurements'
type Finding={category:string;severity:string;locator:string|null;quote:string|null;reason:string;suggestion:string;rule_refs?:Array<{category:string;version:number}>;evidence?:Array<{title:string;version:string}>}
type Run={id:string;created_at:string;metrics:Record<string,number|null>|null;telemetry:Telemetry|null}
type Comparison={title:string;baseline:Run;candidate:Run;metrics_comparable:boolean;deltas:Record<string,number>;configuration_changed:Record<string,boolean>;findings_diff:{new:Finding[];not_reproduced:Finding[];changed:Array<{before:Finding;after:Finding}>;counts:Record<string,number>}}
const props=defineProps<{cases:Array<{id:string;title:string}>;runs:Array<{id:string;case_id:string;status:string;created_at:string}>}>()
const caseId=ref(''),baseline=ref(''),candidate=ref(''),result=ref<Comparison|null>(null),busy=ref(false),error=ref('')
const available=computed(()=>props.runs.filter(run=>run.case_id===caseId.value&&run.status==='completed').slice().sort((a,b)=>a.created_at.localeCompare(b.created_at)))
watch(available,runs=>{if(!runs.some(r=>r.id===baseline.value))baseline.value=runs[0]?.id||'';if(!runs.some(r=>r.id===candidate.value))candidate.value=runs[runs.length-1]?.id||''})
watch([caseId,baseline,candidate],()=>{result.value=null;error.value=''})
const labels:Record<string,string>={matched:'匹配条目',extra_findings:'额外发现（待复核）',missed:'漏报',severity_mismatch:'等级差异',quote_mismatch:'摘录差异',locator_mismatch:'定位差异'}
const configLabels:Record<string,string>={model:'模型',model_base_url:'接口',prompt_sha256:'提示词',rules:'检查项',knowledge:'知识版本',embedding_model:'嵌入模型'}
const changedConfiguration=computed(()=>Object.entries(result.value?.configuration_changed||{}).filter(([,value])=>value).map(([key])=>configLabels[key]||key).join('、'))
const rows=computed(()=>Object.entries(labels).map(([key,label])=>({key,label,before:result.value?.baseline.metrics?.[key]??'—',after:result.value?.candidate.metrics?.[key]??'—',delta:result.value?.deltas[key]})))
async function compare(){
  if(!caseId.value||!baseline.value||!candidate.value)return
  busy.value=true
  const selection=JSON.stringify([caseId.value,baseline.value,candidate.value])
  try{const {data}=await api.get(`/evaluations/cases/${caseId.value}/compare`,{params:{baseline:baseline.value,candidate:candidate.value}});if(selection===JSON.stringify([caseId.value,baseline.value,candidate.value])){result.value=data;error.value=''}}
  catch(e){error.value=errorText(e)}finally{busy.value=false}
}
const date=(value:string)=>new Date(value).toLocaleString()
const rules=(f:Finding)=>(f.rule_refs||[]).map(r=>`${r.category} v${r.version}`).join('、')||'未关联'
</script>
<template>
  <section class="comparison-panel"><h3>同一样例 · 两次运行对比</h3><p class="muted small">固定答案保持不变，查看两次结果和用量的差异。额外发现不直接视为误报，差异仍需法务核对。</p>
    <div class="comparison-selectors"><label class="field">固定样例<el-select v-model="caseId" aria-label="选择对比样例" placeholder="选择样例"><el-option v-for="item in cases" :key="item.id" :value="item.id" :label="item.title"/></el-select></label><label class="field">基线运行<el-select v-model="baseline" aria-label="选择基线运行" placeholder="已完成的运行"><el-option v-for="run in available" :key="run.id" :value="run.id" :label="date(run.created_at)+' · '+run.id.slice(0,8)"/></el-select></label><label class="field">候选运行<el-select v-model="candidate" aria-label="选择候选运行" placeholder="已完成的运行"><el-option v-for="run in available" :key="run.id" :value="run.id" :label="date(run.created_at)+' · '+run.id.slice(0,8)"/></el-select></label><el-button type="primary" :loading="busy" :disabled="!baseline||!candidate||baseline===candidate" @click="compare">对比运行</el-button></div>
    <p v-if="caseId&&available.length<2" class="muted small">该样例至少需要两次已完成的评测，才可对比。</p>
    <el-alert v-if="error" type="error" :title="error" :closable="false"/>
    <template v-if="result"><el-alert v-if="changedConfiguration" type="warning" :title="'以下配置已变化：'+changedConfiguration+'。请结合版本核对差异，不自动认定为质量提升。'" :closable="false"/><el-alert v-if="!result.metrics_comparable" type="warning" title="指标口径不一致，仅展示原始结果，不计算增减。" :closable="false"/>
      <el-table :data="rows"><el-table-column prop="label" label="指标" min-width="150"/><el-table-column prop="before" label="基线"/><el-table-column prop="after" label="候选"/><el-table-column label="候选－基线"><template #default="{row}">{{row.delta===undefined?'—':row.delta>0?'+'+row.delta:row.delta}}</template></el-table-column></el-table>
      <div class="comparison-runtimes"><div><h4>基线 · {{date(result.baseline.created_at)}}</h4><RuntimeMetrics :data="result.baseline.telemetry"/></div><div><h4>候选 · {{date(result.candidate.created_at)}}</h4><RuntimeMetrics :data="result.candidate.telemetry"/></div></div>
      <el-collapse><el-collapse-item :title="'新增发现（待判断） · '+result.findings_diff.counts.new"><div v-for="(f,i) in result.findings_diff.new" :key="i" class="source"><b>{{f.category}} · {{f.locator||'未定位'}}</b><p>{{f.reason}}</p><p>建议：{{f.suggestion}}</p></div></el-collapse-item><el-collapse-item :title="'基线发现本次未复现 · '+result.findings_diff.counts.not_reproduced"><div v-for="(f,i) in result.findings_diff.not_reproduced" :key="i" class="source"><b>{{f.category}} · {{f.locator||'未定位'}}</b><p>{{f.reason}}</p></div></el-collapse-item><el-collapse-item :title="'匹配条目的内容变化 · '+result.findings_diff.counts.changed"><div v-for="(pair,i) in result.findings_diff.changed" :key="i" class="comparison-diff"><div v-for="(f,key) in pair" :key="key"><b>{{key==='before'?'基线':'候选'}} · {{f.category}} · {{f.severity}}</b><p class="muted small">{{f.locator||'未定位'}}</p><blockquote>{{f.quote||'无原文摘录'}}</blockquote><p>{{f.reason}}</p><p>建议：{{f.suggestion}}</p><p class="muted small">规则：{{rules(f)}}<br>知识：{{(f.evidence||[]).map(e=>e.title+' '+e.version).join('、')||'无'}}</p></div></div></el-collapse-item></el-collapse>
      <p class="muted small">差异按类别及原文位置／摘录匹配，每类最多展示 50 项。未复现不直接等于漏报；统计匹配也不代表法律结论正确。系统耗时和人工复核耗时不能相互替代。</p>
    </template>
  </section>
</template>
