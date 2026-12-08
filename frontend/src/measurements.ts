export type Telemetry = {
  execution_id:string;status:string;queue_wait_ms:number|null;execution_ms:number|null;
  model_call_count:number;model_failures:number;known_total_tokens:number|null;calls_missing_usage:number;validation_failures:number;
  stages:Array<{name:string;status:string;duration_ms:number;validation_failures:number}>;
  model_calls:Array<{stage:string;model:string;elapsed_ms:number;status:string;prompt_tokens:number|null;completion_tokens:number|null;total_tokens:number|null}>
}
export function duration(ms:number|null|undefined):string{
  if(ms===null||ms===undefined)return '未采集'
  if(ms<1000)return `${Math.round(ms)} ms`
  return `${(ms/1000).toFixed(2)} 秒`
}
