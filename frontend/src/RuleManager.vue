<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, errorText } from './api'
type Rule={id:string;category:string;instruction:string;contract_type:string;party:string;active:boolean;version:number}
const rules=ref<Rule[]>([]), loading=ref(false)
const types:Record<string,string>={general:'通用合同',purchase:'采购合同',sales:'销售合同'}
const parties:Record<string,string>={any:'任意立场',buyer:'采购方',seller:'销售方',party_a:'甲方',party_b:'乙方'}
const fresh=()=>({category:'',instruction:'',contract_type:'general',party:'any',active:true})
const draft=ref(fresh()), showNew=ref(false), query=ref('')
const filtered=computed(()=>rules.value.filter(rule=>(rule.category+' '+rule.instruction).includes(query.value.trim())))
async function load(){try{rules.value=(await api.get('/rules')).data}catch(e){ElMessage.error(errorText(e))}}
async function save(rule:Rule){loading.value=true;try{await api.put(`/rules/${rule.id}`,rule);await load();ElMessage.success('检查项已保存，新版本用于之后的审阅')}catch(e){ElMessage.error(errorText(e))}finally{loading.value=false}}
async function add(){loading.value=true;try{await api.post('/rules',draft.value);draft.value=fresh();showNew.value=false;await load();ElMessage.success('检查项已创建')}catch(e){ElMessage.error(errorText(e))}finally{loading.value=false}}
onMounted(load)
</script>
<template>
  <div class="section-heading"><div><h2>企业审阅检查项</h2><p>按合同类型和立场匹配；已保存报告保留原有规则版本。</p></div><div class="row"><el-button @click="load">刷新</el-button><el-button type="primary" @click="showNew=!showNew">{{showNew?'收起新增':'新增检查项'}}</el-button></div></div>
  <div class="rule-toolbar"><el-input v-model="query" aria-label="搜索检查项" placeholder="搜索检查类别或要求" clearable/><span class="muted small">共 {{rules.length}} 项 · 点击检查项展开编辑</span></div>
  <el-collapse class="rule-accordion">
    <el-collapse-item v-for="rule in filtered" :key="rule.id" :name="rule.id"><template #title><div class="rule-summary"><b>{{rule.category}}</b><span>{{types[rule.contract_type]}}</span><span>{{parties[rule.party]}}</span><el-tag :type="rule.active?'success':'info'" size="small">{{rule.active?'生效':'停用'}}</el-tag><small>v{{rule.version}}</small></div></template>
      <div class="rule-editor"><div class="rule-field-grid"><label class="field">检查类别<el-input v-model="rule.category" aria-label="检查类别"/></label><label class="field">适用合同类型<el-select v-model="rule.contract_type" aria-label="适用合同类型"><el-option v-for="(label,key) in types" :key="key" :value="key" :label="label"/></el-select></label><label class="field">适用立场<el-select v-model="rule.party" aria-label="适用立场"><el-option v-for="(label,key) in parties" :key="key" :value="key" :label="label"/></el-select></label></div><label class="field">检查要求<el-input v-model="rule.instruction" aria-label="检查要求" type="textarea" :rows="3"/></label><div class="rule-editor-footer"><el-switch v-model="rule.active" aria-label="检查项生效状态" active-text="启用此检查项"/><el-button type="primary" :disabled="loading" @click="save(rule)">保存为新版本</el-button></div></div>
    </el-collapse-item>
  </el-collapse>
  <el-empty v-if="!filtered.length" description="没有匹配的检查项"/>
  <div v-if="showNew" class="finding stack new-rule-panel"><h3>新增检查项</h3><div class="rule-field-grid"><label class="field">检查类别<el-input v-model="draft.category" aria-label="新检查类别" placeholder="例如：付款"/></label><label class="field">适用合同类型<el-select v-model="draft.contract_type" aria-label="新规则适用合同类型"><el-option v-for="(label,key) in types" :key="key" :value="key" :label="label"/></el-select></label><label class="field">适用立场<el-select v-model="draft.party" aria-label="新规则适用立场"><el-option v-for="(label,key) in parties" :key="key" :value="key" :label="label"/></el-select></label></div><label class="field">检查要求<el-input v-model="draft.instruction" aria-label="新规则检查要求" type="textarea" :rows="3" placeholder="填写企业法务确认的检查要求"/></label><el-button type="primary" :disabled="loading" @click="add">创建检查项</el-button></div>
  <p class="muted small">通用检查项适用于所有合同类型；任意立场适用于所有立场。两项条件同时满足才会使用。</p>
</template>
