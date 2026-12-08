<script setup lang="ts">
import { duration, type Telemetry } from './measurements'
defineProps<{data:Telemetry|null|undefined}>()
const stages:Record<string,string>={extract:'合同解析',facts:'要素提取',context:'规则与知识检索',assess:'风险分析',validate:'引用校验',persist:'草稿／评测保存'}
const statuses:Record<string,string>={completed:'完成',failed:'失败',lost:'执行权失效',processing:'执行中'}
</script>
<template>
  <div class="measurement-section">
    <h3>本次系统执行记录</h3>
    <p v-if="!data" class="muted small">该次执行未采集分阶段耗时与用量，历史数据不会补记。</p>
    <template v-else>
      <div class="measurement-grid"><div><span>本次排队</span><b>{{duration(data.queue_wait_ms)}}</b></div><div><span>本次系统执行</span><b>{{data.execution_ms===null?'执行中':duration(data.execution_ms)}}</b></div><div><span>模型调用</span><b>{{data.model_call_count}} 次</b><small>调用／JSON 解析失败 {{data.model_failures}} 次</small></div><div><span>已返回的 Token 用量</span><b>{{data.known_total_tokens===null?'未返回':data.known_total_tokens.toLocaleString()}}</b><small v-if="data.calls_missing_usage">{{data.calls_missing_usage}} 次调用缺少用量，不计入上述数值</small></div></div>
      <el-collapse><el-collapse-item title="分阶段耗时与模型调用明细"><el-table :data="data.stages" empty-text="阶段尚未完成"><el-table-column label="阶段"><template #default="{row}">{{stages[row.name]||row.name}}</template></el-table-column><el-table-column label="耗时"><template #default="{row}">{{duration(row.duration_ms)}}</template></el-table-column><el-table-column label="结果"><template #default="{row}">{{statuses[row.status]||row.status}}</template></el-table-column><el-table-column prop="validation_failures" label="输出校验失败次数"/></el-table><el-table :data="data.model_calls" empty-text="暂无模型调用记录"><el-table-column label="所属阶段"><template #default="{row}">{{stages[row.stage]||row.stage}}</template></el-table-column><el-table-column prop="model" label="模型"/><el-table-column label="耗时"><template #default="{row}">{{duration(row.elapsed_ms)}}</template></el-table-column><el-table-column label="Token"><template #default="{row}">{{row.total_tokens===null?'未返回':row.total_tokens}}</template></el-table-column><el-table-column label="结果"><template #default="{row}">{{statuses[row.status]||row.status}}</template></el-table-column></el-table></el-collapse-item></el-collapse>
      <p class="muted small">仅统计本次执行，不含其他重试的用量与知识问答；用量为接口返回值，不等于费用。阶段耗时包含处理开销，不能相加当作人工审阅耗时。</p>
    </template>
  </div>
</template>
