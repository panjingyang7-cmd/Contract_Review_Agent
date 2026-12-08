"""Real-process fault injection; models and graph outputs are never substituted.

Uses an isolated restored PostgreSQL database. A control barrier pauses the old
process AFTER its actual graph/model result is computed, before business writes.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import psutil
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.models import User, WorkJob
from backend.auth import hasher
from backend.schema import migrate_database
from backend.worker import run_once


def child(barrier, kind):
    if barrier:
        import backend.agent as agent
        import backend.evaluation as evaluation
        module = agent if kind == "review" else evaluation
        original = module.graph
        def invoke(state):
            result = original().invoke(state)  # actual parsing, retrieval and model calls
            barrier.with_suffix('.ready').write_text('real graph completed', encoding='utf-8')
            deadline = time.monotonic() + 240
            while not barrier.with_suffix('.release').exists():
                if time.monotonic() > deadline:
                    raise TimeoutError("验证控制等待超时")
                time.sleep(.1)
            return result
        module.graph = lambda: SimpleNamespace(invoke=invoke)
    # Deliberately reuse the worker name. Each claim still needs a new execution ID.
    print(json.dumps({'ran': run_once('fencing-test-worker')}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--child', action='store_true')
    parser.add_argument('--barrier', type=Path)
    parser.add_argument('--kind', choices=['review','evaluation'], default='review')
    args = parser.parse_args()
    cfg = settings()
    if not (make_url(cfg.database_url).database or '').startswith('contracts_restore_'):
        raise RuntimeError('仅允许在隔离恢复数据库验证')
    if not cfg.milvus_collection.startswith('contract_knowledge_restore_'):
        raise RuntimeError('仅允许使用隔离向量集合')
    if args.child:
        child(args.barrier, args.kind)
        return
    migrate_database()
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(WorkJob).where(WorkJob.status.in_(['queued','processing']))):
            raise RuntimeError('恢复库存在其他未完成任务，请先处理后再验证')
    tenant = 'fence-' + secrets.token_hex(4)
    password = secrets.token_urlsafe(24)
    with SessionLocal.begin() as db:
        db.add(User(tenant_id=tenant,email='admin@fence.local',role='admin',password_hash=hasher.hash(password)))
    output = PROJECT_ROOT/'restore_checks'/tenant
    output.mkdir()
    children = []
    logs = []
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    env=os.environ.copy()
    # Short, real leases reduce the waiting time of fault injection only.
    env.update({'WORKER_LEASE_SECONDS':'12','WORKER_HEARTBEAT_SECONDS':'2'})
    def spawn(name, kind='review', barrier=None):
        log=(output/f'{name}.log').open('wb');logs.append(log)
        command=[sys.executable,'-m','scripts.verify_execution_fencing','--child','--kind',kind]
        if barrier: command+=['--barrier',str(barrier)]
        process=subprocess.Popen(command,cwd=PROJECT_ROOT,env=env,stdout=log,stderr=log)
        children.append(process)
        return process
    def wait_ready(process, barrier):
        deadline=time.monotonic()+180
        while not barrier.with_suffix('.ready').exists():
            if process.poll() is not None: raise RuntimeError('旧进程未产生真实结果，请检查日志')
            if time.monotonic()>deadline: raise TimeoutError('模型未及时完成')
            time.sleep(.2)
    api_log=(output/'api.log').open('wb');logs.append(api_log)
    api=subprocess.Popen([sys.executable,'-m','uvicorn','backend.main:app','--host','127.0.0.1','--port',str(port)],cwd=PROJECT_ROOT,env=env,stdout=api_log,stderr=api_log)
    children.append(api)
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=150) as client:
            for _ in range(100):
                if api.poll() is not None: raise RuntimeError('API 启动失败')
                try:
                    if client.get('/api/health').status_code==200: break
                except httpx.HTTPError: pass
                time.sleep(.3)
            else: raise TimeoutError('API 启动超时')
            def request(method,path,headers=None,**kwargs):
                response=client.request(method,path,headers=headers,**kwargs)
                response.raise_for_status()
                return response.json()
            def login(email):
                data=request('POST','/api/auth/login',json={'tenant_id':tenant,'email':email,'password':password})
                return {'Authorization':'Bearer '+data['token']}
            admin=login('admin@fence.local')
            legal_id=request('POST','/api/users',admin,json={'email':'legal@fence.local','password':password,'role':'legal'})['id']
            legal=login('legal@fence.local')
            case_id=None
            results=[]
            for name,kind,kill in [('late_review','review',False),('late_evaluation','evaluation',False),('killed_review','review',True)]:
                if kind=='review':
                    sample=PROJECT_ROOT/'samples'/'采购设备合同_测试样本.docx'
                    upload=request('POST','/api/contracts',admin,data={'title':name,'party':'采购方','reviewer_id':legal_id},files={'file':(sample.name,sample.read_bytes())})
                    target_id=upload['review_id'];path=f'/api/reviews/{target_id}'
                else:
                    target_id=request('POST',f'/api/evaluations/cases/{case_id}/runs',admin)['id']
                    path=f'/api/evaluations/runs/{target_id}'
                barrier=output/name
                first=spawn(name+'-A',kind,barrier)
                wait_ready(first,barrier)
                if kill:
                    first.kill();first.wait(timeout=15)
                else:
                    psutil.Process(first.pid).suspend()  # stops main thread AND renewal thread
                try:
                    with SessionLocal() as db:
                        job=db.scalar(select(WorkJob).where(WorkJob.target_id==target_id,WorkJob.tenant_id==tenant))
                        job_id=job.id
                    contender=spawn(name+'-early-B',kind)
                    assert contender.wait(timeout=30)==0
                    early_lines=(output/f'{name}-early-B.log').read_text(encoding='utf-8').splitlines()
                    assert json.loads(early_lines[-1])['ran'] is False
                    deadline=time.monotonic()+25
                    while True:
                        with SessionLocal() as db:
                            expired=db.scalar(select(WorkJob.id).where(WorkJob.id==job_id,WorkJob.lease_until < func.clock_timestamp()))
                        if expired: break
                        if time.monotonic()>deadline: raise TimeoutError('被挂起进程的租约未过期')
                        time.sleep(.2)
                    second=spawn(name+'-B',kind)
                    assert second.wait(timeout=180)==0
                    report=request('GET',path,legal if kind=='review' else admin)
                    assert report['status']==('pending_legal' if kind=='review' else 'completed')
                    if kind=='review':
                        for finding in report['findings']:
                            request('PUT',f"/api/reviews/{target_id}/findings/{finding['id']}",legal,json={
                                'severity':finding['severity'],'status':'confirmed','reason':finding['reason'],
                                'suggestion':finding['suggestion'],'reviewer_note':'隔离故障验证，仅验证流程'})
                        request('POST',f'/api/reviews/{target_id}/publish',legal)
                    before=request('GET',path,legal if kind=='review' else admin)
                finally:
                    if not kill and first.poll() is None:
                        barrier.with_suffix('.release').write_text('resume old execution',encoding='utf-8')
                        psutil.Process(first.pid).resume()
                if not kill: assert first.wait(timeout=30)==0
                after=request('GET',path,legal if kind=='review' else admin)
                assert before==after, '旧进程覆盖了有效结果'
                history=request('GET',f'/api/operations/jobs/{job_id}/attempts',admin)
                assert sorted(item['status'] for item in history['items'])==['completed','lost']
                assert len({item['id'] for item in history['items']})==2
                if name=='late_review':
                    case_id=request('POST','/api/evaluations/cases',admin,json={'review_id':target_id})['id']
                result={'scenario':name,'kind':kind,'history_statuses':[item['status'] for item in history['items']],
                        'final_status':after['status'],'old_result_did_not_overwrite':True,'live_lease_not_stolen':True}
                results.append(result)
                print(json.dumps(result),flush=True)
            audit={'real_http':True,'real_postgresql':True,'real_chat_model':cfg.model_name,
                   'fault_injection':'actual process suspend/resume or kill after real graph result',
                   'lease_seconds':12,'heartbeat_seconds':2,'scenarios':results}
            (output/'verification.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf-8')
            print('audit:',output/'verification.json',flush=True)
    finally:
        for process in children:
            if process.poll() is None:
                try: psutil.Process(process.pid).resume()
                except psutil.Error: pass
                process.kill();process.wait(timeout=15)
        for log in logs: log.close()


if __name__=='__main__':
    main()
