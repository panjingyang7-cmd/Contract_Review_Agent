<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { api, errorText } from './api'
import { ElMessage } from 'element-plus'
import TaskMonitor from './TaskMonitor.vue'
import SecurityCenter from './SecurityCenter.vue'
import RuleManager from './RuleManager.vue'
import UiIcon from './UiIcon.vue'
import RuntimeMetrics from './RuntimeMetrics.vue'
import LegalTimer from './LegalTimer.vue'
import EvaluationComparison from './EvaluationComparison.vue'
import type { Telemetry } from './measurements'

type User = { id:string; email:string; role:string }
type RuleRef = {id:string;version:number;category:string;instruction:string;contract_type:string;party:string}
type Finding = { id:string; category:string; severity:string; locator:string|null; quote:string|null; reason:string; suggestion:string; evidence:Array<{title:string;version:string;locator:string;text:string}>;rule_refs:RuleRef[]; status:string; reviewer_note:string|null; needs_verification:boolean; feedback_labels:string[]; feedback_note:string }
type Provenance = {model:string;model_base_url:string;embedding_model:string;prompt_sha256:Record<string,string>;rules:Array<{category:string;version:number}>;knowledge:Array<{title:string;version:string}>}
type Review = { telemetry:Telemetry|null;id:string;contract_id:string;title:string;party:string;contract_type:string;rule_snapshot:RuleRef[]|null;status:string;stage:string;error:string|null;summary:string|null;facts:Record<string,string>|null;findings:Finding[];rejected_findings:Finding[];risk_counts:{high:number;medium:number;low:number}|null;provenance:Provenance|null }
type EvaluationCase = {id:string;title:string;source_review_id:string;expected_count:number}
type EvaluationRun = {telemetry?:Telemetry|null;id:string;case_id:string;title:string;status:string;stage:string;error:string|null;metrics:Record<string,number|null>|null;provenance:Provenance;created_at:string}
type EvaluationDetail = EvaluationRun & {expected_findings:Array<{category:string;severity:string;quote:string|null;locator:string|null;reason:string;suggestion:string;evidence_refs:Array<{document_id:string;version:string;locator:string}>}>;predicted_findings:Array<{category:string;severity:string;quote:string|null;locator:string|null;reason:string;suggestion:string}>|null}
const user = ref<User|null>(JSON.parse(localStorage.getItem('user') || 'null'))
const email = ref(''), password = ref(''), tenantId = ref('default'), busy = ref(false), page = ref('dashboard')
const reviews = ref<Array<{id:string;title:string;status:string;stage:string;created_at:string}>>([])
const selected = ref<Review|null>(null), users = ref<User[]>([])
const title = ref(''), party = ref('采购方'), reviewer = ref(''), file = ref<File|null>(null)
const contractType=ref('general')
const contractTypes:Record<string,string>={general:'通用合同',purchase:'采购合同',sales:'销售合同'}
const docs = ref<Array<{id:string;title:string;kind:string;version:string;active:boolean}>>([])
const docTitle = ref(''), docKind = ref('policy'), docVersion = ref('1.0'), docFile = ref<File|null>(null)
const docUploading = ref(false), docFileInput = ref<HTMLInputElement|null>(null)
const newEmail = ref(''), newPassword = ref(''), newRole = ref('business')
const question = ref(''), answer = ref(''), sources = ref<Array<{title:string;version:string;locator:string;text:string}>>([])
const asking = ref(false)
const loggingIn=ref(false), refreshError=ref(''), menuOpen=ref(false), adminTab=ref('knowledge')
const exportingReport=ref(false)
const mobileMedia=window.matchMedia('(max-width:700px)'), isMobile=ref(mobileMedia.matches)
function viewportChanged(){isMobile.value=mobileMedia.matches;if(!isMobile.value)menuOpen.value=false}
function closeMenu(event:KeyboardEvent){if(event.key==='Escape')menuOpen.value=false}
const search=ref(''), reviewFilter=ref('all'), reviewPage=ref(1)
const roleNames:Record<string,string>={admin:'管理员',legal:'法务',business:'业务人员'}
const statusNames:Record<string,string>={queued:'排队中',processing:'审阅中',pending_legal:'待法务复核',published:'已发布',failed:'处理失败',completed:'已完成',pending:'待复核',confirmed:'已确认',modified:'已修改',rejected:'已驳回'}
const severityNames:Record<string,string>={high:'高风险',medium:'中风险',low:'低风险'}
function statusType(value:string):'info'|'success'|'warning'|'danger'{return value==='failed'?'danger':value==='published'||value==='completed'||value==='confirmed'?'success':value==='pending_legal'||value==='pending'||value==='modified'?'warning':'info'}
const pageTitles:Record<string,string>={dashboard:'合同工作台',upload:'发起合同审阅',review:'审阅详情',chat:'知识问答',admin:'知识与规则',evaluation:'质量评测',monitor:'任务监控',security:'账号与审计'}
const pageDescriptions:Record<string,string>={dashboard:'跟进每一份合同，从风险识别到法务确认。',upload:'选择审阅立场，让分析更贴近你的业务。',review:'核对原文与依据，形成可追溯的审阅意见。',chat:'从授权材料中寻找答案，每个回答都有据可查。',admin:'维护企业知识、审阅标准和业务账号。',evaluation:'以法务确认的报告为基线，持续检查审阅质量。',monitor:'查看任务状态，及时发现排队和执行异常。',security:'管理账号访问权限，追溯关键操作。'}
const navigation=computed(()=>[
  {id:'dashboard',label:'合同工作台',icon:'dashboard',group:'workspace'},
  ...(user.value?.role!=='legal'?[{id:'upload',label:'发起审阅',icon:'upload',group:'workspace'}]:[]),
  {id:'chat',label:'知识问答',icon:'chat',group:'workspace'},
  ...(user.value?.role==='admin'?[{id:'admin',label:'知识与规则',icon:'admin',group:'manage'},{id:'evaluation',label:'质量评测',icon:'evaluation',group:'manage'},{id:'monitor',label:'任务监控',icon:'monitor',group:'manage'}]:[]),
  {id:'security',label:user.value?.role==='admin'?'账号与审计':'账号安全',icon:'security',group:'manage'}])
const stats=computed(()=>[
  {label:'全部合同',value:reviews.value.length,note:'当前账号可查看',icon:'document',tone:'slate'},
  {label:'待法务复核',value:reviews.value.filter(r=>r.status==='pending_legal').length,note:'等待逐条核对',icon:'evaluation',tone:'amber'},
  {label:'正在处理',value:reviews.value.filter(r=>['queued','processing'].includes(r.status)).length,note:'排队及 AI 审阅',icon:'clock',tone:'teal'},
  {label:'已发布报告',value:reviews.value.filter(r=>r.status==='published').length,note:'已完成法务确认',icon:'check',tone:'green'}])
const tabs=computed(()=>[{id:'all',label:'全部合同',count:reviews.value.length},{id:'pending_legal',label:'待复核',count:stats.value[1].value},{id:'active',label:'处理中',count:stats.value[2].value},{id:'published',label:'已发布',count:stats.value[3].value},{id:'failed',label:'异常',count:reviews.value.filter(r=>r.status==='failed').length}])
const filteredReviews=computed(()=>reviews.value.filter(r=>(reviewFilter.value==='all'||(reviewFilter.value==='active'?['queued','processing'].includes(r.status):r.status===reviewFilter.value))&&r.title.toLowerCase().includes(search.value.trim().toLowerCase())))
const displayedReviews=computed(()=>filteredReviews.value.slice((reviewPage.value-1)*10,reviewPage.value*10))
watch([search,reviewFilter],()=>{reviewPage.value=1})
watch(()=>filteredReviews.value.length,()=>{reviewPage.value=Math.min(reviewPage.value,Math.max(1,Math.ceil(filteredReviews.value.length/10)))})
function navigate(target:string){menuOpen.value=false;page.value=target;if(target==='dashboard'){selected.value=null;refresh()}if(target==='admin')loadAdmin();if(target==='evaluation')loadEvaluation()}
function dateText(value:string){return value?new Date(value).toLocaleDateString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit'}):'—'}
function chooseFile(event:Event){file.value=(event.target as HTMLInputElement).files?.[0]||null}
function askExample(value:string){question.value=value}
const manualCategory = ref(''), manualSeverity = ref('medium'), manualQuote = ref(''), manualReason = ref(''), manualSuggestion = ref('')
const legalUsers = computed(() => users.value.filter(x => x.role === 'legal'))
const isReviewer = computed(() => user.value?.role === 'legal')
const publishedReviews = computed(() => reviews.value.filter(x => x.status === 'published'))
const evaluationCases = ref<EvaluationCase[]>([]), evaluationRuns = ref<EvaluationRun[]>([])
const evalReviewId = ref(''), selectedEval = ref<EvaluationDetail|null>(null), evaluationBusy = ref(false)
const feedbackSummary = ref<{published_findings:number;unlabeled:number;labels:Record<string,number>}|null>(null)
const feedbackOptions = [{value:'correct',label:'判断正确'},{value:'false_positive',label:'误报'},
  {value:'severity_error',label:'风险等级不准'},{value:'locator_error',label:'原文定位不准'},
  {value:'evidence_error',label:'依据不准'}]
let timer: number | undefined

async function login() {
  if(loggingIn.value)return
  if(!email.value.trim()||!password.value){ElMessage.warning('请填写邮箱和密码');return}
  loggingIn.value=true
  try { const {data} = await api.post('/auth/login', {tenant_id:tenantId.value,email:email.value,password:password.value}); localStorage.setItem('token',data.token); localStorage.setItem('user',JSON.stringify(data.user)); user.value=data.user; await refresh() }
  catch(e){ElMessage.error(errorText(e))}
  finally{loggingIn.value=false}
}
function logout(){localStorage.removeItem('token');localStorage.removeItem('user');user.value=null;selected.value=null;page.value='dashboard';reviews.value=[];users.value=[];answer.value='';sources.value=[];evaluationCases.value=[];evaluationRuns.value=[];selectedEval.value=null;docs.value=[];password.value=''}
async function refresh(){
  if (!user.value) return
  try {const [r,u]=await Promise.all([api.get('/reviews'),api.get('/users')]);reviews.value=r.data;users.value=u.data;
    refreshError.value='';if(selected.value&&page.value==='review') await openReview(selected.value.id)
  } catch(e){refreshError.value=errorText(e);ElMessage.error(errorText(e))}
}
async function openReview(id:string){try{selected.value=(await api.get(`/reviews/${id}`)).data;page.value='review'}catch(e){ElMessage.error(errorText(e))}}
async function upload(){
  if(!title.value.trim()){ElMessage.warning('请填写合同名称');return}
  if(!reviewer.value){ElMessage.warning('请选择法务审核人');return}
  if(!file.value){ElMessage.warning('请选择文件');return}
  if(!/\.(pdf|docx)$/i.test(file.value.name)){ElMessage.warning('请选择 PDF 或 DOCX 合同文件');return}
  if(file.value.size>15*1024*1024){ElMessage.warning('文件不能超过 15 MB');return}
  busy.value=true
  try {const form=new FormData();form.append('title',title.value);form.append('party',party.value);form.append('reviewer_id',reviewer.value);form.append('file',file.value);
    form.append('contract_type',contractType.value)
    const {data}=await api.post('/contracts',form);ElMessage.success('已创建审阅任务');await refresh();await openReview(data.review_id);file.value=null;title.value=''}
  catch(e){ElMessage.error(errorText(e))} finally{busy.value=false}
}
async function retry(){if(!selected.value)return;try{await api.post(`/reviews/${selected.value.id}/retry`);await refresh()}catch(e){ElMessage.error(errorText(e))}}
async function download(){if(!selected.value)return;try{const {data}=await api.get(`/contracts/${selected.value.contract_id}/file`,{responseType:'blob'});const url=URL.createObjectURL(data);const link=document.createElement('a');link.href=url;link.download=selected.value.title;link.click();URL.revokeObjectURL(url)}catch(e){ElMessage.error(errorText(e))}}
async function exportReport(){
  if(!selected.value||exportingReport.value)return
  const report=selected.value
  exportingReport.value=true
  try{
    const {data,headers}=await api.get(`/reviews/${report.id}/export.docx`,{responseType:'blob'})
    const encoded=/filename\*=UTF-8''([^;]+)/i.exec(headers['content-disposition']||'')?.[1]
    const name=encoded?decodeURIComponent(encoded):`${report.title}_最终审阅报告.docx`
    const url=URL.createObjectURL(data),link=document.createElement('a')
    link.href=url;link.download=name;document.body.appendChild(link);link.click();link.remove()
    window.setTimeout(()=>URL.revokeObjectURL(url),1000)
    ElMessage.success('已发起 Word 报告下载')
  }catch(e){
    const blob=(e as {response?:{data?:unknown}}).response?.data
    if(blob instanceof Blob){
      try{const body=JSON.parse(await blob.text());ElMessage.error(String(body.detail||'报告导出失败'))}
      catch{ElMessage.error(errorText(e))}
    }else ElMessage.error(errorText(e))
  }finally{exportingReport.value=false}
}
async function addManual(){if(!selected.value)return;try{await api.post(`/reviews/${selected.value.id}/findings`,{category:manualCategory.value,severity:manualSeverity.value,quote:manualQuote.value||null,reason:manualReason.value,suggestion:manualSuggestion.value,reviewer_note:''});manualCategory.value='';manualQuote.value='';manualReason.value='';manualSuggestion.value='';await openReview(selected.value.id)}catch(e){ElMessage.error(errorText(e))}}
async function saveFinding(f:Finding){
  if(!selected.value)return
  try{await api.put(`/reviews/${selected.value.id}/findings/${f.id}`,{severity:f.severity,status:f.status,reason:f.reason,suggestion:f.suggestion,reviewer_note:f.reviewer_note||''});ElMessage.success('已保存复核记录');await openReview(selected.value.id)}catch(e){ElMessage.error(errorText(e))}
}
async function saveFeedback(f:Finding){
  if(!selected.value)return
  try{await api.put(`/reviews/${selected.value.id}/findings/${f.id}/feedback`,{labels:f.feedback_labels,note:f.feedback_note});ElMessage.success('质量反馈已保存');await openReview(selected.value.id)}
  catch(e){ElMessage.error(errorText(e))}
}
async function publish(){if(!selected.value)return;try{await api.post(`/reviews/${selected.value.id}/publish`);await openReview(selected.value.id);ElMessage.success('报告已发布')}catch(e){ElMessage.error(errorText(e))}}
async function loadAdmin(){try{docs.value=(await api.get('/knowledge')).data}catch(e){ElMessage.error(errorText(e))}}
async function addDoc(){
  if(docUploading.value)return
  if(!docTitle.value.trim()||!docVersion.value.trim()){ElMessage.warning('请填写材料标题和版本');return}
  if(!docFile.value){ElMessage.warning('请选择要上传的 PDF 或 DOCX 文件');return}
  if(!/\.(pdf|docx)$/i.test(docFile.value.name)){ElMessage.warning('仅支持 PDF 和 DOCX 文件');return}
  if(docFile.value.size>15*1024*1024){ElMessage.warning('文件不能超过 15 MB');return}
  const form=new FormData()
  form.append('title',docTitle.value.trim());form.append('kind',docKind.value);form.append('version',docVersion.value.trim());form.append('file',docFile.value)
  docUploading.value=true
  try{
    await api.post('/knowledge',form)
    ElMessage.success('材料已上传并完成索引')
    docFile.value=null
    if(docFileInput.value)docFileInput.value.value=''
    await loadAdmin()
  }catch(e){ElMessage.error(errorText(e))}
  finally{docUploading.value=false}
}
async function deactivate(id:string){try{await api.post(`/knowledge/${id}/deactivate`);await loadAdmin()}catch(e){ElMessage.error(errorText(e))}}
async function addUser(){try{await api.post('/users',{email:newEmail.value,password:newPassword.value,role:newRole.value});ElMessage.success('用户已创建');newEmail.value='';newPassword.value='';await refresh()}catch(e){ElMessage.error(errorText(e))}}
async function loadEvaluation(){
  try{const [cases,runs,summary]=await Promise.all([api.get('/evaluations/cases'),api.get('/evaluations/runs'),api.get('/evaluations/feedback-summary')]);evaluationCases.value=cases.data;evaluationRuns.value=runs.data;feedbackSummary.value=summary.data}
  catch(e){ElMessage.error(errorText(e))}
}
async function addEvaluationCase(){
  if(!evalReviewId.value){ElMessage.warning('请选择已发布的报告');return}
  try{await api.post('/evaluations/cases',{review_id:evalReviewId.value});ElMessage.success('已加入固定评测集');evalReviewId.value='';await loadEvaluation()}
  catch(e){ElMessage.error(errorText(e))}
}
async function runEvaluationCase(id:string){
  evaluationBusy.value=true
  try{await api.post(`/evaluations/cases/${id}/runs`);ElMessage.success('评测已开始');await loadEvaluation()}
  catch(e){ElMessage.error(errorText(e))} finally{evaluationBusy.value=false}
}
async function openEvaluationRun(id:string){
  try{selectedEval.value=(await api.get(`/evaluations/runs/${id}`)).data}
  catch(e){ElMessage.error(errorText(e))}
}
async function ask(){
  if(asking.value)return
  if(question.value.trim().length<2){ElMessage.warning('请输入至少两个字的问题');return}
  asking.value=true;answer.value='';sources.value=[]
  try{const {data}=await api.post('/chat',{question:question.value.trim(),contract_id:selected.value?.contract_id || null});answer.value=data.answer;sources.value=data.sources}
  catch(e){ElMessage.error(errorText(e))}
  finally{asking.value=false}
}
onMounted(()=>{mobileMedia.addEventListener('change',viewportChanged);window.addEventListener('keydown',closeMenu);window.addEventListener('session-expired',logout);refresh();timer=window.setInterval(()=>{if(user.value && (page.value==='dashboard'||selected.value?.status==='processing'||selected.value?.status==='queued'))refresh();if(page.value==='evaluation'&&evaluationRuns.value.some(x=>x.status==='queued'||x.status==='processing'))loadEvaluation()},5000)})
onUnmounted(()=>{clearInterval(timer);mobileMedia.removeEventListener('change',viewportChanged);window.removeEventListener('keydown',closeMenu);window.removeEventListener('session-expired',logout)})
</script>

<template>
  <div v-if="!user" class="login-layout">
    <section class="login-story" aria-label="平台介绍">
      <div class="brand-lockup"><span class="brand-symbol"><UiIcon name="document"/></span><div><b>商务合同审阅</b><span>AGENT WORKSPACE</span></div></div>
      <div class="login-story-body"><span class="eyebrow">有据可循 · 审阅有序</span><h1>让每一份合同，<br>有据可审。</h1><p>从条款识别到法务确认，<br>把分散的审阅工作，汇成清晰的业务流程。</p><div class="login-flow"><span>合同解析</span><UiIcon name="chevron"/><span>风险草稿</span><UiIcon name="chevron"/><span>法务复核</span></div></div>
      <div class="login-story-note"><UiIcon name="security"/>按租户授权访问 · 重要操作可追溯</div>
    </section>
    <section class="login-side"><form class="login-form" @submit.prevent="login"><div class="login-form-mark"><UiIcon name="document"/></div><span class="eyebrow">欢迎回来</span><h2>登录工作空间</h2><p class="muted">使用你的企业账号，继续合同审阅工作。</p>
      <label class="field">租户 ID<el-input v-model="tenantId" aria-label="租户 ID" autocomplete="organization" placeholder="default" size="large"/></label>
      <label class="field">登录邮箱<el-input v-model="email" aria-label="登录邮箱" autocomplete="username" placeholder="请输入企业邮箱" size="large"/></label>
      <label class="field">密码<el-input v-model="password" aria-label="密码" autocomplete="current-password" type="password" show-password placeholder="请输入登录密码" size="large"/></label>
      <el-button class="login-submit" type="primary" native-type="submit" :loading="loggingIn" size="large">进入工作空间<UiIcon name="arrow"/></el-button>
      <p class="login-help">账号由企业管理员创建。忘记密码请联系管理员。</p>
    </form><p class="login-bottom">商务合同辅助审阅 Agent · 辅助意见由法务最终确认</p></section>
  </div>
  <div v-else class="workspace-shell">
    <a class="skip-link" href="#main-content">跳转到主要内容</a>
    <button v-if="menuOpen" class="sidebar-backdrop" aria-label="关闭导航" @click="menuOpen=false"></button>
    <aside id="workspace-nav" class="workspace-sidebar" :class="{'is-open':menuOpen}" :inert="isMobile&&!menuOpen">
      <div class="brand-lockup"><span class="brand-symbol"><UiIcon name="document"/></span><div><b>商务合同审阅</b><span>AGENT WORKSPACE</span></div></div>
      <nav aria-label="主导航"><template v-for="group in [{id:'workspace',label:'工作空间'},{id:'manage',label:'管理与设置'}]" :key="group.id"><p class="nav-group-label">{{group.label}}</p><button v-for="item in navigation.filter(n=>n.group===group.id)" :key="item.id" class="nav-item" :class="{'is-active':page===item.id||(item.id==='dashboard'&&page==='review')}" :aria-current="page===item.id?'page':undefined" @click="navigate(item.id)"><UiIcon :name="item.icon"/><span>{{item.label}}</span><span v-if="item.id==='dashboard'&&stats[1].value" class="nav-count">{{stats[1].value}}</span></button></template></nav>
      <div class="sidebar-note"><UiIcon name="security"/><b>审阅有依据，结论有复核</b><p>风险草稿经法务确认后发布。</p></div>
      <div class="sidebar-bottom">条款定位<span>·</span>知识引用<span>·</span>版本追溯</div>
    </aside>
    <div class="workspace-main">
      <header class="workspace-topbar"><div class="topbar-location"><button class="mobile-menu" aria-label="展开导航" aria-controls="workspace-nav" :aria-expanded="menuOpen" @click="menuOpen=!menuOpen">☰</button><span>工作空间</span><UiIcon name="chevron"/><b>{{pageTitles[page]||'合同审阅'}}</b></div><div class="profile-area"><span class="profile-avatar">{{user.email.charAt(0).toUpperCase()}}</span><div class="profile-text"><b>{{user.email}}</b><span>{{roleNames[user.role]||user.role}}</span></div><button class="logout-button" aria-label="退出登录" title="退出登录" @click="logout"><UiIcon name="logout"/></button></div></header>
      <main id="main-content" class="workspace-content" tabindex="-1">
        <div class="page-heading"><div><span class="eyebrow">{{page==='dashboard'?'CONTRACT OVERVIEW':'CONTRACT WORKSPACE'}}</span><h1>{{page==='security'&&user.role!=='admin'?'账号安全':pageTitles[page]}}</h1><p>{{pageDescriptions[page]}}</p></div><el-button v-if="page==='dashboard'&&user.role!=='legal'" type="primary" size="large" @click="navigate('upload')"><UiIcon name="plus"/>发起合同审阅</el-button><el-button v-else-if="page==='dashboard'" size="large" @click="refresh"><UiIcon name="refresh"/>刷新任务</el-button></div>
        <template v-if="page==='dashboard'">
          <el-alert v-if="refreshError" type="error" :title="refreshError" :closable="false" show-icon/>
          <div class="stats-grid"><article v-for="stat in stats" :key="stat.label" class="stat-card"><div class="stat-top"><span>{{stat.label}}</span><span class="stat-icon" :class="stat.tone"><UiIcon :name="stat.icon"/></span></div><strong>{{stat.value.toString().padStart(2,'0')}}</strong><p>{{stat.note}}</p></article></div>
          <section class="content-card contract-list" aria-labelledby="contract-list-title"><div class="section-heading"><div><h2 id="contract-list-title">合同审阅列表</h2><p>集中查看进度、处理待办与已发布报告。</p></div><el-button @click="refresh"><UiIcon name="refresh"/>刷新</el-button></div><div class="list-toolbar"><div class="filter-tabs" aria-label="按合同状态筛选"><button v-for="tab in tabs" :key="tab.id" :class="{'is-active':reviewFilter===tab.id}" :aria-pressed="reviewFilter===tab.id" @click="reviewFilter=tab.id">{{tab.label}}<span>{{tab.count}}</span></button></div><el-input v-model="search" class="contract-search" aria-label="搜索合同名称" placeholder="搜索合同名称" clearable><template #prefix><UiIcon name="search"/></template></el-input></div>
          <el-table :data="displayedReviews" class="contract-table"><el-table-column label="合同名称" min-width="260"><template #default="{row}"><button class="contract-name" @click="openReview(row.id)"><span class="document-tile"><UiIcon name="document"/></span><span><b>{{row.title}}</b><small>{{row.created_at?'创建于 '+dateText(row.created_at):'合同审阅任务'}}</small></span></button></template></el-table-column><el-table-column label="审阅状态" width="155"><template #default="{row}"><el-tag :type="statusType(row.status)" effect="light"><span class="status-dot"></span>{{statusNames[row.status]||row.status}}</el-tag></template></el-table-column><el-table-column label="当前阶段" min-width="160"><template #default="{row}"><span class="muted">{{row.stage==='queued'?'等待处理':row.stage}}</span></template></el-table-column><el-table-column label="操作" width="132" align="right"><template #default="{row}"><el-button link type="primary" @click="openReview(row.id)">{{row.status==='published'?'查看报告':'查看详情'}}<UiIcon name="chevron"/></el-button></template></el-table-column><template #empty><div class="empty-state"><span class="empty-icon"><UiIcon name="document"/></span><b>{{reviews.length?'没有匹配的合同':'开始你的第一份合同审阅'}}</b><p>{{reviews.length?'试试其他名称或状态筛选。':'上传电子版 PDF 或 DOCX，选择立场并指定法务审核人。'}}</p><el-button v-if="!reviews.length&&user.role!=='legal'" type="primary" @click="navigate('upload')">上传合同</el-button></div></template></el-table>
          <div class="table-footer"><span>共 {{filteredReviews.length}} 份合同</span><el-pagination v-model:current-page="reviewPage" :total="filteredReviews.length" :page-size="10" layout="prev,pager,next" hide-on-single-page/></div></section>
          <div class="quick-grid"><button class="quick-card" @click="navigate('chat')"><span class="quick-icon"><UiIcon name="chat"/></span><div><h3>查阅企业知识</h3><p>向已授权的制度与范本提问，查看引用来源。</p></div><UiIcon name="arrow"/></button><div class="workflow-card"><b>审阅流程</b><div><span>上传合同</span><UiIcon name="chevron"/><span>AI 草稿</span><UiIcon name="chevron"/><span>法务复核</span><UiIcon name="chevron"/><span>发布报告</span></div></div></div>
        </template>
        <template v-else-if="page==='upload'">
          <div class="upload-layout"><section class="content-card upload-card"><div class="section-heading"><div><h2>合同与审阅信息</h2><p>清晰的业务信息能帮助匹配适用的审阅规则。</p></div><span class="step-label">01 / 发起任务</span></div><el-form label-position="top" @submit.prevent="upload"><el-form-item label="合同名称" required><el-input v-model="title" aria-label="合同名称" placeholder="例如：办公设备采购合同" maxlength="255"/></el-form-item><div class="form-grid"><el-form-item label="合同类型" required><el-select v-model="contractType" aria-label="合同类型"><el-option v-for="(label,key) in contractTypes" :key="key" :label="label" :value="key"/></el-select></el-form-item><el-form-item label="我方立场" required><el-select v-model="party" aria-label="我方立场"><el-option v-for="p in ['采购方','销售方','甲方','乙方']" :key="p" :label="p" :value="p"/></el-select></el-form-item></div><el-form-item label="法务审核人" required><el-select v-model="reviewer" aria-label="法务审核人" placeholder="选择负责本次复核的法务" no-data-text="暂无可用法务账号，请联系管理员"><el-option v-for="p in legalUsers" :key="p.id" :label="p.email" :value="p.id"/></el-select></el-form-item><el-form-item label="合同文件" required><label class="file-upload-zone"><UiIcon name="upload"/><strong>{{file?file.name:'点击选择合同文件'}}</strong><span>{{file?(file.size/1024/1024).toFixed(2)+' MB · 点击更换文件':'支持电子版 PDF、DOCX，单个文件不超过 15 MB'}}</span><input type="file" aria-label="选择合同文件" accept=".pdf,.docx" @change="chooseFile"/></label></el-form-item><div class="form-footer"><span><UiIcon name="security"/>文件按当前租户授权访问</span><el-button type="primary" :loading="busy" @click="upload">上传并开始审阅<UiIcon name="arrow"/></el-button></div></el-form></section><aside class="upload-guide content-card"><span class="guide-label">准备好再开始</span><h3>一次清晰的审阅，<br>从完整材料开始。</h3><ol><li><b>上传可提取文字的合同</b><p>扫描件暂不支持，请使用电子版文件。</p></li><li><b>确认合同类型和我方立场</b><p>系统据此匹配企业检查项与审阅要求。</p></li><li><b>由法务确认最终意见</b><p>AI 先生成风险草稿，再由指定法务逐条复核。</p></li></ol></aside></div>
        </template>
        <section v-else-if="page==='chat'" class="chat-layout"><div class="content-card chat-card"><div class="chat-intro"><span class="chat-symbol"><UiIcon name="chat"/></span><h2>从企业材料中，找到有依据的答案。</h2><p>回答基于已授权知识材料，引用会标明文档、版本和原文位置。</p></div><div v-if="selected" class="context-chip"><UiIcon name="document"/>当前合同：{{selected.title}}<button aria-label="移除合同上下文" @click="selected=null">×</button></div><div class="question-examples"><button @click="askExample('采购合同审阅指引对付款条件有什么要求？')">采购合同付款条件</button><button @click="askExample('销售合同审阅指引对验收条款有哪些要求？')">销售合同验收要求</button><button @click="askExample('商务合同保密条款需要核对哪些内容？')">保密条款核对要点</button></div><label class="field">你的问题<el-input v-model="question" aria-label="知识问答问题" type="textarea" :rows="4" placeholder="输入你想核对的问题，例如付款条件或验收要求……"/></label><div class="question-actions"><span class="muted small">涉及合同条款时，可从审阅详情进入此页。</span><el-button type="primary" :loading="asking" :disabled="asking" @click="ask">{{asking?'正在检索材料':'检索并回答'}}<UiIcon name="arrow"/></el-button></div><div v-if="answer||asking" class="answer-section" aria-live="polite"><span class="eyebrow">{{asking?'正在分析':'回答'}}</span><p v-if="asking" class="muted">正在检索相关材料并整理来源，请稍候。</p><div class="report">{{answer}}</div></div></div><aside class="content-card sources-card"><div class="section-heading"><h3>引用来源</h3><span class="count-pill">{{sources.length}}</span></div><div v-if="!sources.length" class="sources-empty"><UiIcon name="document"/><p>回答生成后，<br>在这里核对文档来源。</p></div><article v-for="(s,i) in sources" :key="s.title+s.locator" class="citation-card"><span class="citation-number">{{i+1}}</span><h4>{{s.title}}</h4><p class="muted small">{{s.version}} · {{s.locator}}</p><p>{{s.text}}</p></article></aside></section>
        <section v-else-if="page==='admin'" class="content-card management-card"><el-tabs v-model="adminTab"><el-tab-pane label="知识材料" name="knowledge"><div class="section-heading"><div><h2>制度与合同范本</h2><p>上传生效材料，为审阅与问答提供可追溯的依据。</p></div><span class="count-pill">{{docs.filter(d=>d.active).length}} 份生效材料</span></div><div class="knowledge-upload"><label class="field">材料标题<el-input v-model="docTitle" aria-label="材料标题" placeholder="例如：采购合同审阅指引"/></label><label class="field">材料类型<el-select v-model="docKind" aria-label="材料类型"><el-option label="制度" value="policy"/><el-option label="范本" value="template"/></el-select></label><label class="field">版本<el-input v-model="docVersion" aria-label="材料版本" placeholder="例如：v1.0"/></label><label class="field knowledge-file">上传文件<input ref="docFileInput" type="file" aria-label="选择知识材料" accept=".pdf,.docx" @change="docFile=($event.target as HTMLInputElement).files?.[0]||null"/></label><el-button type="primary" :loading="docUploading" :disabled="docUploading" @click="addDoc">{{docUploading?'正在索引':'上传并索引'}}</el-button></div><p v-if="docUploading" class="muted" aria-live="polite">正在解析并建立知识索引，请等待完成提示。</p><div class="knowledge-grid"><article v-for="d in docs" :key="d.id" class="knowledge-card"><div class="row"><span class="document-tile"><UiIcon name="document"/></span><el-tag :type="d.active?'success':'info'">{{d.active?'生效':'已停用'}}</el-tag></div><h3>{{d.title}}</h3><p>{{d.kind==='policy'?'制度指引':'合同范本'}}<span>·</span>{{d.version}}</p><el-button v-if="d.active" link type="danger" @click="deactivate(d.id)">停用此版本</el-button></article></div><el-empty v-if="!docs.length" description="暂无知识材料，上传第一份企业审阅指引。"/></el-tab-pane><el-tab-pane label="审阅规则" name="rules" lazy><RuleManager/></el-tab-pane><el-tab-pane label="创建账号" name="users"><div class="section-heading"><div><h2>创建成员账号</h2><p>为同一租户的业务人员或法务分配账号。</p></div></div><el-form label-position="top" class="account-create"><el-form-item label="登录邮箱"><el-input v-model="newEmail" aria-label="新用户邮箱" placeholder="请输入邮箱"/></el-form-item><el-form-item label="初始密码"><el-input v-model="newPassword" aria-label="新用户初始密码" type="password" show-password autocomplete="new-password" placeholder="至少 10 位"/></el-form-item><el-form-item label="账号角色"><el-select v-model="newRole" aria-label="新用户角色"><el-option label="业务人员" value="business"/><el-option label="法务" value="legal"/><el-option label="管理员" value="admin"/></el-select></el-form-item><el-button type="primary" @click="addUser">创建账号</el-button><p class="muted small">已有账号的启用、停用请前往「账号与审计」。</p></el-form></el-tab-pane></el-tabs></section>
        <section v-else-if="page==='review'" class="content-card report-card">
<template v-if="page==='review'&&selected"><div class="report-toolbar"><el-button @click="navigate('dashboard')">返回合同列表</el-button><el-button v-if="selected.status==='published'" type="primary" :loading="exportingReport" @click="exportReport">导出 Word 报告</el-button><el-button @click="navigate('chat')"><UiIcon name="chat"/>就本合同提问</el-button></div><div class="row"><h2>{{selected.title}}</h2><el-tag :type="statusType(selected.status)">{{statusNames[selected.status]||selected.status}}</el-tag><el-button @click="refresh">刷新</el-button><el-button v-if="selected.status==='failed'" @click="retry">重试</el-button></div><div class="muted">合同类型：{{contractTypes[selected.contract_type]||selected.contract_type}} · 我方立场：{{selected.party}} · 当前阶段：{{selected.stage}}</div><el-alert v-if="selected.error" type="error" :title="selected.error" show-icon/><p>{{selected.summary}}</p><div v-if="selected.risk_counts" class="row"><el-tag type="danger">高风险 {{selected.risk_counts.high}}</el-tag><el-tag type="warning">中风险 {{selected.risk_counts.medium}}</el-tag><el-tag type="success">低风险 {{selected.risk_counts.low}}</el-tag></div><dl v-if="selected.facts" class="facts-grid"><div v-for="(label,key) in {parties:'合同主体',subject:'合同标的',amount:'合同金额',term:'履行期限',contract_type:'文本识别类型'}" :key="key"><dt>{{label}}</dt><dd>{{selected.facts[key]||'未提取'}}</dd></div></dl><el-button link type="primary" @click="download">下载原合同</el-button><el-collapse v-if="selected.rule_snapshot?.length"><el-collapse-item title="本次审阅采用的检查项快照"><div v-for="r in selected.rule_snapshot" :key="r.id" class="source small">{{r.category}} · v{{r.version}}：{{r.instruction}}</div></el-collapse-item></el-collapse><template v-if="user.role!=='business'||selected.status==='published'"><RuntimeMetrics :data="selected.telemetry"/><LegalTimer :review-id="selected.id" :status="selected.status" :can-edit="isReviewer"/></template><h3>{{selected.status==='published'?'法务确认的风险':'待复核发现'}}（{{selected.findings.length}}）</h3>
        <div v-for="f in selected.findings" :key="f.id" class="finding" :class="f.severity"><div class="row"><b>{{f.category}}</b><el-tag :type="f.severity==='high'?'danger':f.severity==='medium'?'warning':'success'">{{severityNames[f.severity]||f.severity}}</el-tag><el-tag v-if="f.needs_verification" type="warning">待人工核实</el-tag><el-tag :type="statusType(f.status)">{{statusNames[f.status]||f.status}}</el-tag></div><p class="muted">{{f.locator||'未定位到条款'}}</p><div v-if="f.quote" class="quote"><span class="quote-label">合同原文</span>{{f.quote}}</div><p><b>风险说明：</b>{{f.reason}}</p><p><b>修改建议：</b>{{f.suggestion}}</p><div v-for="r in f.rule_refs||[]" :key="r.id" class="source small"><b>参考检查项：{{r.category}} · v{{r.version}}</b><br>{{r.instruction}}</div><p v-if="!f.rule_refs?.length" class="muted small">未关联可核验的检查项，意见仍需法务核实。</p><div v-for="s in f.evidence" :key="s.title+s.locator" class="source small">{{s.title}} · {{s.version}} · {{s.locator}}：{{s.text}}</div>
          <div v-if="isReviewer&&selected.status==='pending_legal'" class="stack"><div class="row"><el-select v-model="f.severity" style="width:120px"><el-option v-for="v in ['high','medium','low']" :key="v" :value="v" :label="severityNames[v]||v"/></el-select><el-select v-model="f.status" style="width:150px"><el-option label="确认" value="confirmed"/><el-option label="修改" value="modified"/><el-option label="驳回" value="rejected"/></el-select></div><el-input v-model="f.reason" type="textarea" placeholder="风险说明"/><el-input v-model="f.suggestion" type="textarea" placeholder="修改建议"/><el-input v-model="f.reviewer_note" placeholder="法务备注"/><el-button type="primary" @click="saveFinding(f)">保存复核</el-button></div>
          <div v-if="isReviewer&&(selected.status==='pending_legal'||selected.status==='published')" class="feedback-box">
            <b>AI 质量反馈</b>
            <template v-if="f.feedback_labels.includes('missed')"><el-tag type="warning">法务补充 · AI 漏报</el-tag></template>
            <template v-else><el-select v-model="f.feedback_labels" multiple collapse-tags placeholder="选择质量标签" style="min-width:260px"><el-option v-for="option in feedbackOptions" :key="option.value" :value="option.value" :label="option.label"/></el-select><el-input v-model="f.feedback_note" placeholder="可填写具体原因"/><el-button @click="saveFeedback(f)">保存反馈</el-button></template>
          </div>
        </div><div v-if="selected.status==='published'&&selected.rejected_findings.length"><h3>已驳回记录（{{selected.rejected_findings.length}}）</h3><p class="muted">以下条目不计入最终风险，仅供追溯复核过程。</p><div v-for="f in selected.rejected_findings" :key="f.id" class="finding"><b>{{f.category}}</b><p class="muted">{{f.locator||'未定位到条款'}}</p><div v-if="f.quote" class="quote"><span class="quote-label">合同原文</span>{{f.quote}}</div><p>原发现：{{f.reason}}</p><p v-if="f.reviewer_note">法务意见：{{f.reviewer_note}}</p></div></div><div v-if="isReviewer&&selected.status==='pending_legal'" class="finding stack"><h3>补充人工发现</h3><el-input v-model="manualCategory" placeholder="风险类别"/><el-select v-model="manualSeverity"><el-option v-for="v in ['high','medium','low']" :key="v" :value="v" :label="severityNames[v]||v"/></el-select><el-input v-model="manualReason" type="textarea" placeholder="风险说明"/><el-input v-model="manualSuggestion" type="textarea" placeholder="修改建议"/><el-button @click="addManual">添加</el-button></div><el-button v-if="isReviewer&&selected.status==='pending_legal'" type="success" @click="publish">发布最终报告</el-button></template>
      <div v-if="page==='review'&&selected&&isReviewer&&selected.status==='published'&&selected.rejected_findings.length" class="feedback-box">
        <h3>已驳回条目的质量反馈</h3>
        <div v-for="f in selected.rejected_findings" :key="f.id" class="finding stack">
          <b>{{f.category}}</b>
          <el-select v-model="f.feedback_labels" multiple collapse-tags placeholder="选择质量标签"><el-option v-for="option in feedbackOptions" :key="option.value" :value="option.value" :label="option.label"/></el-select>
          <el-input v-model="f.feedback_note" placeholder="可填写具体原因"/>
          <el-button @click="saveFeedback(f)">保存反馈</el-button>
        </div>
      </div>
      </section>
        <section v-else-if="page==='evaluation'" class="content-card evaluation-card"><template v-if="page==='evaluation'">
        <div class="row"><h2>固定样例与运行记录</h2><el-button @click="loadEvaluation">刷新</el-button></div>
        <p class="muted">将已发布的法务报告作为固定答案。每次运行会重新分析同一份合同，并记录模型、提示词、检查项和知识材料版本。</p>
        <div v-if="feedbackSummary" class="source row small"><b>已发布复核反馈</b><span>正确 {{feedbackSummary.labels.correct}}</span><span>误报 {{feedbackSummary.labels.false_positive}}</span><span>等级不准 {{feedbackSummary.labels.severity_error}}</span><span>定位不准 {{feedbackSummary.labels.locator_error}}</span><span>依据不准 {{feedbackSummary.labels.evidence_error}}</span><span>AI 漏报 {{feedbackSummary.labels.missed}}</span><span>尚未标注 {{feedbackSummary.unlabeled}}</span></div>
        <div class="row">
          <el-select v-model="evalReviewId" filterable placeholder="选择已发布报告" style="width:280px"><el-option v-for="r in publishedReviews" :key="r.id" :value="r.id" :label="r.title"/></el-select>
          <el-button type="primary" @click="addEvaluationCase">加入评测集</el-button>
        </div>
        <EvaluationComparison :cases="evaluationCases" :runs="evaluationRuns"/><div v-for="c in evaluationCases" :key="c.id" class="finding">
          <div class="row"><b>{{c.title}}</b><span class="muted">法务确认 {{c.expected_count}} 项</span><el-button :loading="evaluationBusy" @click="runEvaluationCase(c.id)">运行评测</el-button></div>
          <div v-for="run in evaluationRuns.filter(x=>x.case_id===c.id)" :key="run.id" class="evaluation-run">
            <div class="row"><span>{{new Date(run.created_at).toLocaleString()}}</span><el-tag :type="statusType(run.status)">{{statusNames[run.status]||run.status}}</el-tag><span class="muted">{{run.stage}}</span><span>模型：{{run.provenance.model}}</span><el-button link type="primary" @click="openEvaluationRun(run.id)">查看结果与版本</el-button></div>
            <div v-if="run.metrics" class="row small"><span>匹配 {{run.metrics.matched}} / {{run.metrics.expected}}</span><span>额外发现（待复核） {{run.metrics.extra_findings}}</span><span>漏报 {{run.metrics.missed}}</span><span>等级不准 {{run.metrics.severity_mismatch}}</span><span>摘录不准 {{run.metrics.quote_mismatch}}</span><span>定位不准 {{run.metrics.locator_mismatch}}</span><span>引用匹配 {{run.metrics.citation_reference_matches}} / {{run.metrics.citation_reference_cases}}</span></div>
            <el-alert v-if="run.error" type="error" :title="run.error" show-icon/>
          </div>
        </div>
        <div v-if="selectedEval" class="finding stack">
          <div class="row"><h3>{{selectedEval.title}} · 单次评测详情</h3><el-button @click="selectedEval=null">关闭</el-button></div>
          <div v-if="selectedEval.metrics" class="row"><span>匹配 {{selectedEval.metrics.matched}}</span><span>额外发现（待复核） {{selectedEval.metrics.extra_findings}}</span><span>漏报 {{selectedEval.metrics.missed}}</span><span>条目匹配率 {{selectedEval.metrics.precision===null?'—':Math.round((selectedEval.metrics.precision||0)*100)+'%'}}</span><span>条目覆盖率 {{selectedEval.metrics.recall===null?'—':Math.round((selectedEval.metrics.recall||0)*100)+'%'}}</span><span>引用匹配 {{selectedEval.metrics.citation_reference_matches}} / {{selectedEval.metrics.citation_reference_cases}}</span></div>
          <p class="muted small">引用匹配仅比较法务标记“判断正确”的原有来源版本与位置；没有已确认来源时不计算该项。</p>
          <div class="source small">模型 {{selectedEval.provenance.model}} · 嵌入模型 {{selectedEval.provenance.embedding_model}}<br>提示词摘要：要素 {{selectedEval.provenance.prompt_sha256.facts.slice(0,12)}} · 风险 {{selectedEval.provenance.prompt_sha256.assess.slice(0,12)}}<br>检查项：{{selectedEval.provenance.rules.map(x=>x.category+' v'+x.version).join('、')||'无'}}<br>知识材料：{{selectedEval.provenance.knowledge.map(x=>x.title+' '+x.version).join('、')||'无'}}</div>
          <RuntimeMetrics :data="selectedEval.telemetry"/><h4>法务确认的答案</h4><div v-for="(f,i) in selectedEval.expected_findings" :key="i" class="source small">{{f.category}} · {{severityNames[f.severity]||f.severity}} · {{f.locator||'未定位'}}<br>原文：{{f.quote||'无原文摘录'}}<br>意见：{{f.reason}}<br>建议：{{f.suggestion}}</div>
          <h4>本次 AI 草稿</h4><div v-for="(f,i) in selectedEval.predicted_findings||[]" :key="i" class="source small">{{f.category}} · {{severityNames[f.severity]||f.severity}} · {{f.locator||'未定位'}}<br>原文：{{f.quote||'无原文摘录'}}<br>意见：{{f.reason}}<br>建议：{{f.suggestion}}</div>
        </div>
      </template>
</section>
        <section v-else-if="page==='monitor'&&user.role==='admin'" class="content-card module-card"><TaskMonitor @review="openReview" @evaluation="page='evaluation';loadEvaluation();openEvaluationRun($event)"/></section>
        <section v-else-if="page==='security'" class="content-card module-card"><SecurityCenter :role="user.role" :user-id="user.id" @changed="logout"/></section>
        <footer class="workspace-footer"><span>商务合同辅助审阅 Agent</span><span>辅助审阅 · 法务确认 · 全程可追溯</span></footer>
      </main>
    </div>
  </div>
</template>
