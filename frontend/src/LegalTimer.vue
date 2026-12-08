<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { api,errorText } from './api'
const props=defineProps<{reviewId:string;status:string;canEdit:boolean}>()
type Timing={status:string;total_seconds:number|null;sessions:number}
const data=ref<Timing|null>(null),error=ref(''),busy=ref(false),tick=ref(Date.now()),anchor=ref(Date.now())
let requestVersion=0
const names:Record<string,string>={not_recorded:'未记录',running:'计时中',paused:'已暂停',completed:'已完成计时'}
const elapsed=computed(()=>{
  if(data.value?.total_seconds===null||!data.value)return '未记录'
  const seconds=Math.floor(data.value.total_seconds+(data.value.status==='running'&&!error.value?(tick.value-anchor.value)/1000:0))
  return `${Math.floor(seconds/60)} 分 ${Math.max(0,seconds%60).toString().padStart(2,'0')} 秒`
})
async function load(){
  const id=props.reviewId
  const version=++requestVersion
  try{const r=await api.get(`/reviews/${id}/legal-timing`);if(props.reviewId===id&&version===requestVersion){data.value=r.data;anchor.value=Date.now();tick.value=anchor.value;error.value=''}}
  catch(e){if(props.reviewId===id&&version===requestVersion)error.value=errorText(e)}
}
async function action(name:string){
  if(busy.value)return
  busy.value=true
  const id=props.reviewId,version=++requestVersion
  try{const r=await api.post(`/reviews/${id}/legal-timing/${name}`);if(props.reviewId===id&&version===requestVersion){data.value=r.data;anchor.value=Date.now();tick.value=anchor.value;error.value=''}}
  catch(e){if(props.reviewId===id&&version===requestVersion)error.value=errorText(e)}finally{busy.value=false}
}
watch(()=>[props.reviewId,props.status],load,{immediate:true})
const clock=window.setInterval(()=>{tick.value=Date.now()},1000)
const poll=window.setInterval(()=>{if(data.value?.status==='running'&&!busy.value)load()},5000)
onUnmounted(()=>{window.clearInterval(clock);window.clearInterval(poll)})
</script>
<template>
  <div class="legal-timer"><div><span class="eyebrow">法务手动计时</span><strong>{{elapsed}}</strong><span class="muted small">{{data?names[data.status]:'正在读取'}}<template v-if="data?.sessions"> · {{data.sessions}} 段计时</template></span></div><div v-if="canEdit&&status==='pending_legal'" class="row"><el-button v-if="data?.status!=='running'" type="primary" :loading="busy" @click="action('start')">{{data?.status==='not_recorded'?'开始复核计时':'继续计时'}}</el-button><el-button v-else :loading="busy" @click="action('pause')">暂停计时</el-button><el-button v-if="data&&data.status!=='not_recorded'&&data.status!=='completed'" :disabled="busy" @click="action('complete')">完成计时</el-button></div><p>仅记录手动启停区间。离开页面前请暂停；发布报告会停止正在进行的计时。该数值不代表纯人工审阅基线。</p><el-alert v-if="error" type="error" :title="error" :closable="false"/></div>
</template>
