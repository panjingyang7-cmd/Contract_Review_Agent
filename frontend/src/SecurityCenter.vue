<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, errorText } from './api'
const props=defineProps<{role:string;userId:string}>()
const emit=defineEmits<{changed:[]}>()
type Account={id:string;email:string;role:string;active:boolean}
type Event={id:string;actor_email:string|null;action:string;target_id:string|null;outcome:string;created_at:string}
const accounts=ref<Account[]>([]), events=ref<Event[]>([]), total=ref(0), page=ref(1), action=ref('')
const current=ref(''), next=ref(''), repeat=ref(''), busy=ref(false), error=ref('')
const roles:Record<string,string>={admin:"管理员",legal:"法务",business:"业务人员"}
const labels:Record<string,string>={'login.success':'登录成功','login.failed':'登录失败','login.blocked':'登录受限','password.changed':'修改密码','password.failed':'密码核验失败','user.created':'创建账号','user.disabled':'停用账号','user.enabled':'启用账号','contract.uploaded':'上传合同','contract.downloaded':'请求下载合同','finding.reviewed':'复核风险','finding.added':'补充风险','report.published':'发布报告','report.exported':'导出最终报告','knowledge.uploaded':'上传知识材料','knowledge.deactivated':'停用知识材料','access.denied':'访问被拒绝'}
async function load(){
  if(props.role!=='admin')return
  try{const [u,a]=await Promise.all([api.get('/security/users'),api.get('/security/audit',{params:{action:action.value||undefined,offset:(page.value-1)*20,limit:20}})]);accounts.value=u.data;events.value=a.data.items;total.value=a.data.total;error.value=''}
  catch(e){error.value=errorText(e)}
}
Object.assign(labels,{'legal_timer.start':'开始复核计时','legal_timer.pause':'暂停复核计时','legal_timer.complete':'完成复核计时','legal_timer.published':'发布时停止计时','review.retried':'重试审阅','finding.feedback':'记录质量反馈','rule.created':'创建检查项','rule.changed':'修改检查项'})
async function toggle(account:Account){
  try{await ElMessageBox.confirm(`${account.active?'停用后该账号的现有登录会立即失效；其历史合同和审核分配保留。确认停用':'确认启用'} ${account.email}？`,'账号状态');await api.patch(`/security/users/${account.id}/active`,{active:!account.active});await load()}
  catch(e){if(e!=='cancel'&&e!=='close')ElMessage.error(errorText(e))}
}
async function password(){
  if(next.value.length<10){ElMessage.warning('新密码至少 10 位');return}
  if(next.value!==repeat.value){ElMessage.warning('两次新密码不一致');return}
  busy.value=true
  try{await api.post('/auth/password',{current_password:current.value,new_password:next.value});current.value=next.value=repeat.value='';ElMessage.success('密码已修改，请重新登录');emit('changed')}
  catch(e){ElMessage.error(errorText(e))}finally{busy.value=false}
}
function filter(){page.value=1;load()}
onMounted(load)
</script>
<template>
  <h2>账号安全</h2>
  <p class="muted">修改密码后，当前账号在所有设备上的旧登录都会失效，需要重新登录。</p>
  <div class="stack" style="max-width:400px">
    <label class="field">当前密码<el-input v-model="current" aria-label="当前密码" type="password" show-password autocomplete="current-password" placeholder="输入当前密码"/></label>
    <label class="field">新密码<el-input v-model="next" aria-label="新密码" type="password" show-password autocomplete="new-password" placeholder="新密码至少 10 位"/></label>
    <label class="field">确认新密码<el-input v-model="repeat" aria-label="确认新密码" type="password" show-password autocomplete="new-password" placeholder="再次输入新密码"/></label>
    <el-button type="primary" :loading="busy" @click="password">修改密码并重新登录</el-button>
  </div>
  <template v-if="role==='admin'">
    <div class="row"><h3>本租户账号</h3><el-button @click="load">刷新</el-button></div>
    <el-alert v-if="error" :title="error" type="error" :closable="false"/>
    <el-table :data="accounts" empty-text="暂无账号"><el-table-column prop="email" label="邮箱"/><el-table-column label="角色"><template #default="{row}">{{roles[row.role]||row.role}}</template></el-table-column><el-table-column label="状态"><template #default="{row}">{{row.active?'启用':'停用'}}</template></el-table-column><el-table-column label="操作"><template #default="{row}"><el-button :disabled="row.id===userId" link @click="toggle(row)">{{row.active?'停用':'启用'}}</el-button></template></el-table-column></el-table>
    <h3>操作审计</h3>
    <p class="muted">记录功能启用后的操作；历史操作不补记。审计不展示密码、令牌和合同正文。下载记录表示通过权限检查的下载请求，不证明文件已完整传输。</p>
    <el-select v-model="action" aria-label="筛选审计操作" clearable placeholder="全部操作" style="width:220px" @change="filter"><el-option v-for="(label,key) in labels" :key="key" :label="label" :value="key"/></el-select>
    <el-table :data="events" empty-text="暂无审计记录"><el-table-column label="时间" min-width="160"><template #default="{row}">{{new Date(row.created_at).toLocaleString()}}</template></el-table-column><el-table-column prop="actor_email" label="操作者" min-width="160"><template #default="{row}">{{row.actor_email||'未登录请求'}}</template></el-table-column><el-table-column label="操作" min-width="140"><template #default="{row}">{{labels[row.action]||row.action}}</template></el-table-column><el-table-column prop="target_id" label="对象编号" min-width="180"/><el-table-column label="结果" width="90"><template #default="{row}">{{row.outcome==='success'?'成功':'拒绝'}}</template></el-table-column></el-table>
    <el-pagination v-model:current-page="page" :total="total" :page-size="20" layout="prev,pager,next,total" @current-change="load"/>
  </template>
</template>
