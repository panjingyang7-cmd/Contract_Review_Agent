"""Real model/HTTP measurement verification in an isolated restored database.

The legal timing intervals below are automated API checks, NOT a human review benchmark.
"""
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from io import BytesIO

import httpx
from docx import Document
from sqlalchemy.engine import make_url

from backend.auth import hasher
from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.models import User
from backend.schema import migrate_database
from backend.worker import run_once


def main():
    cfg=settings()
    if not (make_url(cfg.database_url).database or '').startswith('contracts_restore_'):
        raise RuntimeError('仅允许在隔离恢复库验证')
    if not cfg.milvus_collection.startswith('contract_knowledge_restore_'):
        raise RuntimeError('仅允许使用隔离向量集合')
    migrate_database()
    tenant='measures-'+secrets.token_hex(4)
    password=secrets.token_urlsafe(24)
    with SessionLocal.begin() as db:
        db.add_all([User(tenant_id=t,email='admin@measures.local',role='admin',password_hash=hasher.hash(password)) for t in (tenant,tenant+'-b')])
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    output=PROJECT_ROOT/'restore_checks'/f'{tenant}.json'
    with output.with_suffix('.log').open('wb') as log:
        api=subprocess.Popen([sys.executable,'-m','uvicorn','backend.main:app','--host','127.0.0.1','--port',str(port)],cwd=PROJECT_ROOT,stdout=log,stderr=log)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=150) as client:
                for _ in range(100):
                    if api.poll() is not None: raise RuntimeError('验证 API 启动失败')
                    try:
                        if client.get('/api/health').status_code==200: break
                    except httpx.HTTPError: pass
                    time.sleep(.3)
                else: raise TimeoutError('API 启动超时')
                def request(method,path,headers=None,**kwargs):
                    r=client.request(method,path,headers=headers,**kwargs);r.raise_for_status();return r.json()
                def login(email,t=tenant):
                    result=request('POST','/api/auth/login',json={'tenant_id':t,'email':email,'password':password})
                    return {'Authorization':'Bearer '+result['token']}
                admin=login('admin@measures.local');foreign=login('admin@measures.local',tenant+'-b')
                people={role:request('POST','/api/users',admin,json={'email':role+'@measures.local','password':password,'role':role})['id'] for role in ('business','legal')}
                business=login('business@measures.local');legal=login('legal@measures.local')
                rule={'category':'付款','instruction':'核对全额预付款和不予退款安排，关注采购方的交付保障与退款条件。','contract_type':'purchase','party':'buyer'}
                rule_id=request('POST','/api/rules',admin,json=rule)['id']
                policy=Document()
                policy.add_paragraph('测试采购审阅指引，仅用于接口验证。采购方付款应与交付和验收挂钩；全额预付时应明确交付保障、未交货退款条件和退款期限。')
                policy.add_paragraph('交付条款应写明交付日期和地点，验收条款应明确质量标准、异议期限及不合格处理方式。保密义务和违约责任应明确适用范围，争议解决条款应明确有管辖权的法院或仲裁机构。')
                policy_file=BytesIO();policy.save(policy_file)
                knowledge=request('POST','/api/knowledge',admin,data={'title':'测量验证用采购指引','kind':'policy','version':'test-1'},
                    files={'file':('measurement_policy.docx',policy_file.getvalue())})
                assert knowledge['chunks']>0
                sample=PROJECT_ROOT/'samples'/'采购设备合同_测试样本.docx'
                def upload():
                    return request('POST','/api/contracts',business,data={'title':'计时真实验证','party':'采购方','contract_type':'purchase','reviewer_id':people['legal']},files={'file':(sample.name,sample.read_bytes())})
                uploaded=upload();assert run_once()
                path='/api/reviews/'+uploaded['review_id']
                report=request('GET',path,legal)
                assert report['status']=='pending_legal'
                assert any(d['id']==knowledge['id'] for d in report['provenance']['knowledge'])
                assert any(e['document_id']==knowledge['id'] for f in report['findings'] for e in f['evidence'])
                metrics=report['telemetry']
                assert {s['name'] for s in metrics['stages']}=={'extract','facts','context','assess','validate','persist'}
                assert metrics['model_call_count']>=2 and metrics['execution_ms']>0
                assert all(s['duration_ms']>=0 for s in metrics['stages'])
                assert cfg.model_api_key not in json.dumps(metrics)
                timer=path+'/legal-timing'
                assert request('GET',timer,legal)['total_seconds'] is None
                assert client.post(timer+'/start',headers=admin).status_code==403
                assert client.get(timer,headers=foreign).status_code==404
                assert request('POST',timer+'/start',legal)['sessions']==1
                assert request('POST',timer+'/start',legal)['sessions']==1
                time.sleep(1.1)
                paused=request('POST',timer+'/pause',legal)
                assert paused['status']=='paused' and paused['total_seconds']>=1
                time.sleep(.3)
                assert request('GET',timer,legal)==paused
                assert request('POST',timer+'/start',legal)['sessions']==2
                for finding in report['findings']:
                    request('PUT',path+'/findings/'+finding['id'],legal,json={'severity':finding['severity'],'status':'confirmed',
                        'reason':finding['reason'],'suggestion':finding['suggestion'],'reviewer_note':'自动化验证流程，非专业法务效果标注'})
                request('POST',path+'/publish',legal)
                completed=request('GET',timer,legal)
                assert completed['status']=='completed'
                assert client.post(timer+'/start',headers=legal).status_code==409
                case=request('POST','/api/evaluations/cases',admin,json={'review_id':uploaded['review_id']})['id']
                run_ids=[]
                for index in range(2):
                    if index:
                        request('PUT','/api/rules/'+rule_id,admin,json={**rule,'version':1,'instruction':rule['instruction']+' 核对退款期限是否明确。'})
                    run=request('POST',f'/api/evaluations/cases/{case}/runs',admin)['id']
                    assert run_once()
                    detail=request('GET','/api/evaluations/runs/'+run,admin)
                    assert detail['status']=='completed' and detail['telemetry']['model_call_count']>=2
                    run_ids.append(run)
                compare_path=f'/api/evaluations/cases/{case}/compare?baseline={run_ids[0]}&candidate={run_ids[1]}'
                compare=request('GET',compare_path,admin)
                assert compare['metrics_comparable'] and compare['configuration_changed']['rules']
                assert client.get(compare_path,headers=business).status_code==403
                assert client.get(compare_path,headers=foreign).status_code==404
                # Ask the actual provider for an invalid model. Do not fake an error response.
                failed_upload=upload()
                previous=os.environ.get('MODEL_NAME')
                try:
                    os.environ['MODEL_NAME']='__measurement_invalid_model__'
                    settings.cache_clear()
                    assert run_once()
                finally:
                    if previous is None: os.environ.pop('MODEL_NAME',None)
                    else: os.environ['MODEL_NAME']=previous
                    settings.cache_clear()
                failed=request('GET','/api/reviews/'+failed_upload['review_id'],admin)
                assert failed['status']=='failed' and failed['telemetry']['model_failures']>=1
                assert failed['telemetry']['known_total_tokens'] is None
                result={'real_http':True,'real_postgresql':True,'real_chat_model':cfg.model_name,
                    'review_id':uploaded['review_id'],'review_measurements':metrics,'real_knowledge_citation_document':knowledge['id'],
                    'legal_timer_verification':completed,'legal_intervals_are_automated_checks_not_human_benchmark':True,
                    'comparison':{'case_id':case,'baseline':compare['baseline']['telemetry'],'candidate':compare['candidate']['telemetry'],
                        'deltas':compare['deltas'],'configuration_changed':compare['configuration_changed'],'finding_diff_counts':compare['findings_diff']['counts']},
                    'actual_provider_error':failed['telemetry'],'cross_tenant_denied':True,'business_compare_denied':True}
                output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                print(json.dumps({'review_execution_ms':metrics['execution_ms'],'model_calls':metrics['model_call_count'],
                    'known_tokens':metrics['known_total_tokens'],'stages':len(metrics['stages']),'comparison_completed':True,
                    'actual_provider_failure_recorded':True,'timer_checks_passed':True,'audit':str(output)},ensure_ascii=False),flush=True)
        finally:
            api.terminate();api.wait(timeout=15)


if __name__=='__main__':
    main()
