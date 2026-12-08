"""Real-model verification of contract/party scope and immutable rule versions."""
import json
import secrets
import socket
import subprocess
import sys
import time

import httpx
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
        raise RuntimeError('仅允许在隔离恢复数据库验证')
    if not cfg.milvus_collection.startswith('contract_knowledge_restore_'):
        raise RuntimeError('仅允许使用隔离向量集合')
    migrate_database()
    tenant='rules-'+secrets.token_hex(4)
    password=secrets.token_urlsafe(24)
    with SessionLocal.begin() as db:
        db.add(User(tenant_id=tenant,email='admin@scope.local',role='admin',password_hash=hasher.hash(password)))
        db.add(User(tenant_id=tenant+'-b',email='admin@scope.local',role='admin',password_hash=hasher.hash(password)))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    output=PROJECT_ROOT/'restore_checks'/f'{tenant}.json'
    with output.with_suffix('.log').open('wb') as log:
        api=subprocess.Popen([sys.executable,'-m','uvicorn','backend.main:app','--host','127.0.0.1','--port',str(port)],cwd=PROJECT_ROOT,stdout=log,stderr=log)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',timeout=150,trust_env=False) as client:
                for _ in range(100):
                    if api.poll() is not None: raise RuntimeError('API 启动失败')
                    try:
                        if client.get('/api/health').status_code==200: break
                    except httpx.HTTPError: pass
                    time.sleep(.3)
                else: raise TimeoutError('API 启动超时')
                def request(method,path,headers=None,**kwargs):
                    r=client.request(method,path,headers=headers,**kwargs);r.raise_for_status();return r.json()
                def login(tenant_id,email):
                    data=request('POST','/api/auth/login',json={'tenant_id':tenant_id,'email':email,'password':password})
                    return {'Authorization':'Bearer '+data['token']}
                admin=login(tenant,'admin@scope.local')
                foreign=login(tenant+'-b','admin@scope.local')
                legal_id=request('POST','/api/users',admin,json={'email':'legal@scope.local','password':password,'role':'legal'})['id']
                definitions={
                    'general':dict(category='主体与标的',instruction='核对附件清单是否提供，标的范围是否可以确定。',contract_type='general',party='any'),
                    'buyer':dict(category='付款',instruction='从采购方立场核对全额预付、交付保障和退款安排。若全部预付且未交付也不退款，明确提示采购方资金风险。',contract_type='purchase',party='buyer'),
                    'seller':dict(category='付款',instruction='从销售方立场核对收款账户、开票义务及付款条件是否明确；全额预付对销售方有利，不将预付款本身作为销售方的付款风险。',contract_type='purchase',party='seller'),
                    'sales':dict(category='付款',instruction='从销售方立场核对合同中的收款账户、开票义务及付款条件是否明确。',contract_type='sales',party='seller'),
                }
                ids={key:request('POST','/api/rules',admin,json=value)['id'] for key,value in definitions.items()}
                disabled=request('POST','/api/rules',admin,json=dict(category='付款',instruction='停用的测试规则，不应进入审阅',active=False))['id']
                foreign_id=request('POST','/api/rules',foreign,json=dict(category='付款',instruction='其他租户测试规则，不应进入审阅'))['id']
                sample=PROJECT_ROOT/'samples'/'采购设备合同_测试样本.docx'
                results=[]
                first=None
                for typ,party,expected,key in [('purchase','采购方',{'general','buyer'},'buyer'),('purchase','销售方',{'general','seller'},'seller'),('sales','销售方',{'general','sales'},'sales')]:
                    upload=request('POST','/api/contracts',admin,data={'title':'规则范围真实验证','contract_type':typ,'party':party,'reviewer_id':legal_id},files={'file':(sample.name,sample.read_bytes())})
                    assert run_once()
                    report=request('GET','/api/reviews/'+upload['review_id'],admin)
                    assert report['status']=='pending_legal',report.get('error')
                    actual={rule['id'] for rule in report['rule_snapshot']}
                    assert actual=={ids[name] for name in expected},actual
                    refs=[ref for finding in report['findings'] for ref in finding['rule_refs']]
                    assert all(ref['id'] in actual for ref in refs)
                    assert any(ref['id']==ids[key] for ref in refs), '模型未关联预期的适用规则，请检查真实结果'
                    assert disabled not in actual and foreign_id not in actual
                    results.append({'type':typ,'party':party,'applied_rule_ids':sorted(actual),
                        'findings':len(report['findings']),'rule_reference_count':len(refs),
                        'payment_findings':[{'reason':f['reason'],'suggestion':f['suggestion']} for f in report['findings'] if f['category']=='付款']})
                    if first is None: first=report
                    print(json.dumps({'type':typ,'party':party,'status':report['status'],'applicable_rules':len(actual),'references':len(refs)},ensure_ascii=False),flush=True)
                changed={**definitions['buyer'],'instruction':definitions['buyer']['instruction']+' 同时核对退款期限。','version':1}
                request('PUT','/api/rules/'+ids['buyer'],admin,json=changed)
                assert request('GET','/api/reviews/'+first['id'],admin)==first
                conflict=client.put('/api/rules/'+ids['buyer'],headers=admin,json=changed)
                assert conflict.status_code==409
                upload=request('POST','/api/contracts',admin,data={'title':'规则第二版验证','contract_type':'purchase','party':'采购方','reviewer_id':legal_id},files={'file':(sample.name,sample.read_bytes())})
                assert run_once()
                report=request('GET','/api/reviews/'+upload['review_id'],admin)
                assert report['status']=='pending_legal'
                assert next(r['version'] for r in report['rule_snapshot'] if r['id']==ids['buyer'])==2
                assert request('GET','/api/reviews/'+first['id'],admin)==first
                assert client.put('/api/rules/'+ids['buyer'],headers=foreign,json=changed).status_code==404
                assert request('GET','/api/rules',foreign)[0]['id']==foreign_id
                evidence={'real_http':True,'real_postgresql':True,'real_model':cfg.model_name,
                    'scenarios':results,'old_report_unchanged':True,'new_run_uses_version':2,
                    'foreign_rule_excluded':True,'inactive_rule_excluded':True,'stale_rule_save_status':409}
                output.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
                print('audit:',output,flush=True)
        finally:
            api.terminate();api.wait(timeout=15)


if __name__=='__main__':
    main()
